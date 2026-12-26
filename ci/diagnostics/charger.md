# S10e: зарядка выключенного телефона

Для проверки достаточно обычного заряда. Не разряжать батарею до отключения.
Если при отдельно запланированной загрузке от кабеля доступен уже
авторизованный Ubuntu ADB, снять [отчёт загрузки](../../README.md#read-only-boot-report)
сразу, пока в кольцевом буфере есть начало загрузки. В этом режиме может
не быть ADB, пользовательской сессии, property service или снимков ABOX.
Не включать Android ADB и не менять политику авторизации ради замера.
После обычной перезагрузки у отчёта будет другой `boot_id`.

## Как выбирается режим

Проверены дифф `5c435c1f1cfe`, конфигурация build-5 и логика
`/system/bin/init` Halium 12 #1378. На стенде с подставными `cmdline` и
`bootconfig` запущены `identify_boot_mode` из initrd (штатный BusyBox
под QEMU) и генератор systemd из `ut-24.04-14.1`. В таблице каждый
вход указан отдельно, без других источников режима и переопределений.
Значения Samsung и Android выведены из условий в коде.

| Вход | Samsung `lpcharge` | `systemctl get-default` | Событие Android init |
|---|---|---|---|
| cmdline `androidboot.mode=charger` | 1 | `charger.target` | `charger` |
| cmdline `androidboot.bootreason=usb` | 0 | `charger.target` | `late-init` |
| cmdline `androidboot.mode=charger_debug` | 1 | `charger.target` | `late-init` |
| cmdline `androidboot.mode=usbcharger` | 0 | `charger.target` | `late-init` |
| bootconfig `androidboot.bootreason = "usb"` | 0 | `charger.target` | `late-init` |
| bootconfig `androidboot.mode = "charger"` | 0 | `graphical.target` | `charger` |

`sec_bat_is_lpm_check` проверяет первые семь символов `androidboot.mode`
в командной строке ядра. В `charger.battery.batt_lp_charging` ожидается
`"1"` при установленном флаге, пустая строка при сброшенном и `null`
при недоступном файле. Отдельный параметр `charging_mode` задаёт
`charging_night_mode` и `temp_control_test`. На обычной загрузке
`9665fd37` при `charging_mode=0x3030` файл `batt_lp_charging` был пуст.

В initrd `scripts/halium` сначала выбирает Android при наличии `charger`
в последнем `androidboot.mode`, затем читает `/android-system/build.prop`.
При API ≥26 обработка зарядки передаётся корневой системе Ubuntu.
В #1378 там `ro.build.version.sdk=32`, поэтому во всех строках таблицы
initrd продолжает загрузку Halium. Отсутствие API при ошибке монтирования
Android или флаг `halium_no_avoid_android_mode` могут изменить этот выбор.

`lxc-android-config-charger-generator` принимает в cmdline подстроку
`charger` в значении `androidboot.mode` или точное `androidboot.bootreason=usb`.
В bootconfig он проверяет конкретную строку с `bootreason`. Android
обрабатывает сначала DT (`compatible=android,firmware`), потом cmdline
и bootconfig. Из `ro.boot.mode` получается `ro.bootmode`, по умолчанию
`unknown`. В `SecondStageMain()` проверяется точное значение `charger`.
`ro.boot.bootreason` — отдельное свойство. Учитывать приоритет уже
заданных `ro.*`, если источники расходятся.

После `sys.boot_completed=1` скрипт `bootstat.rc` запускает
`bootstat --record_boot_reason` и отмечает `sys.bootstat.first_boot_completed=1`.
Если `ro.boot.bootreason` не задан, [RecordBootReason](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/bootstat/bootstat.cpp#1352)
может записать в него `sys.boot.reason`. Эта ветвь есть и в бинарнике
#1378. Позднее значение `reboot` само по себе не доказывает, что его
передал загрузчик.

`android.boot_history` сохраняет порядок
[BootReasonAddToHistory](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/bootstat/bootstat.cpp#884):
новая запись в начале, до четырёх строк после удаления повторов. При
недоступном свойстве возвращается `null`, неизвестные причины заменяются
на `other`. В `9665fd37` при `ro.persistent_properties.ready=true` были
только `reboot` с метками `1797898363`, `1797702624`, `1797699526`,
`1797695032`. Первая метка предшествует NTP. Загрузка без `boot_completed`
может не попасть в историю.

## Что сравнивать в отчёте

1. `charger.cmdline`, `charger.bootconfig` и `charger.default_android_dt`.
   Отчёт сохраняет только выбранные параметры. При `androidboot.android_dt_dir`
   стандартный каталог может не совпадать с используемым. `null` у входа
   означает отсутствие файла, доступа или однозначного разбора командной
   строки. Пустой список — нет выбранных параметров в прочитанном файле.
2. `charger.default_target`, `system["charger.target"].ActiveState`,
   `system["graphical.target"].ActiveState` и состояние `usb-moded.service`.
   `charger.target` запускает контейнер Android и запрашивает `usb-moded`.
   После `.coldboot_done` скрипт `lxc-android-ready` в этом режиме запрашивает
   перемонтирование ФС для чтения и выходит без ожидания property service.
   При отсутствии `charger.property_socket` команда `getprop` может получить
   значения из файлов. Успех LXC сам по себе не подтверждает запуск интерфейса.
3. `android["ro.boot.mode"]`, `android["ro.bootmode"]`,
   `android["ro.boot.bootreason"]`, `android.services.charger` и
   `android.services["health-hal-2-1-samsung"]`. Проверить и текущее состояние,
   и `started_ns`. В `init.halium.rc` событие `charger` запускает
   `/system/bin/charger`; в `hw/init.rc` запускается весь класс `charger`.
   `sys.boot_from_charger_mode=1` останавливает его и запускает `late-init`.
   При долгом нажатии питания [Android 12L](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/healthd_mode_charger.cpp#464)
   выбирает этот переход при `ro.enable_boot_charger_mode=true`. Иначе
   проверяет минимальный заряд, разрешающий перезагрузку.
4. `charger.kernel` содержит первые метки известных сообщений в доступной
   части `dmesg`. Проверить выбор Health HAL, запуск графики и выключение.
   `device unplugged: shutting down` означает постановку таймера. Отдельно
   искать его отмену или `shutting down` перед фактическим запросом выключения.
   Строки между `LAST KMSG` и `END LAST KMSG` пропускаются также при подсчёте
   `android_signals`: charger может перепечатать до 32 КиБ прошлой загрузки.
   Если буфер начинается внутри повтора, отбрасываются строки до его конца.
5. Сверить `charger.battery.status`, `capacity`, `voltage_now` (мкВ),
   `temp` (десятые доли °C) и `charger.online` для USB, AC и wireless.
   На этом Samsung `charger.battery.online` — код типа подключения.
   Для питания от ноутбука наблюдалось `4`, при этом `usb/online=1`.

## До появления графики

В #1378 `hw/init.rc:53–78` готовит Android `/linkerconfig`, синхронно
запускает `apexd-bootstrap` и обновляет конфигурацию. При `on init`
явно запрашивается запуск `hwservicemanager` (строка 510). Оба действия
предшествуют выбору `charger` или `late-init`. Пропуск хостовой настройки
для libhybris в `lxc-android-ready` не отменяет раннюю настройку Android.
`android.linkerconfig_roots` показывает точки монтирования по `mountinfo`;
содержимое конфигурации и доступ к библиотекам это не проверяет.

На SM-G970F `/vendor/etc/init/android.hardware.health@2.1-service-samsung.rc`
содержит `class hal charger`, а `android.hardware.health@2.1-samsung.xml`
в `/vendor/etc/vintf/manifest/` объявляет `@2.1::IHealth/default` с
транспортом `hwbinder`. Поэтому Samsung Health запускается и через
`class_start charger`. Время старта процесса не гарантирует регистрацию
интерфейса. Проверить `android["hwservicemanager.ready"]`, состояния
`hwservicemanager` и Samsung Health, ошибки `CANNOT LINK EXECUTABLE`,
падения и повторные запуски.

`/system/bin/charger` вызывает блокирующий
[`IHealth::getService()`](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/charger_utils.cpp#28)
до `STARTING CHARGER MODE`. Встроенная реализация выбирается при возврате
`nullptr`. [libhidl](https://android.googlesource.com/platform/system/libhidl/+/android-12.1.0_r1/transport/ServiceManagement.cpp#740)
может многократно ждать готовности менеджера или объявленного интерфейса.
Секунда между попытками не задаёт общий предел ожидания. При `charger.target`
или известном времени запуска charger `boot.py` дополнительно проверяет
`logcat` с ограничением времени. В `charger.logcat` попадают только
счётчики известных сообщений из выборки последних 512 записей. Общие ошибки
HWBinder возможны и у других клиентов. `null` означает, что прочитать
сообщения не удалось или доступных сообщений нет. Пустая выборка и
отсутствие строк `Charger uses ...` сами по себе не доказывают зависание.

В обычной загрузке `9665fd37` работал `graphical.target`. Первый запуск
`apexd-bootstrap` отмечен на 4,443 с, `hwservicemanager` на 4,993 с,
Samsung Health на 10,993 с. На момент замера `hwservicemanager.ready=true`,
`apexd.status=ready`, `ro.vndk.version=31`. У Android DT были только
`compatible` и `name`, `/proc/bootconfig` отсутствовал, `ro.bootmode=unknown`,
`ro.boot.bootreason=reboot`. Готовность служб до `late-init` при автономной
зарядке ещё не проверена.

## Как читать сообщения экрана

* При `ro.charger.no_ui=true` Android 12L [запускает только цикл Health](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/charger.cpp#27).
  На обычной загрузке S10e этого свойства не было.
* В бинарнике #1378 перед `klog_set_level` задан уровень 6. Сообщения
  `drawing percent`, `wait for battery capacity ready`, `leave screen off`
  и `ignore power-button press` имеют уровень 7.
  [Фильтр libcutils](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/libcutils/klog.cpp#55)
  отбрасывает их до записи в `/dev/kmsg`. По отсутствию этих строк нельзя
  судить о состоянии экрана. `gr_init failed`, `Could not load percent font`,
  ошибки `battery_scale` и `animation missing or unknown battery status`
  имеют уровни 3 или 4.
* В build-5 включён FB, DRM выключен. На обычной загрузке у Ubuntu
  `/dev/graphics/fb0` ведёт на `/dev/fb0`, 1080×2280, 32 бит на пиксель,
  шаг строки 4320 байт. У Android отдельный `/dev`. В `ueventd.rc` для
  `/dev/graphics/*` заданы `0660 root graphics`; процесс charger входит
  в `graphics`. [Драйвер minui](https://android.googlesource.com/platform/bootable/recovery/+/android-12.1.0_r1/minui/graphics_fbdev.cpp#58)
  открывает `/dev/graphics/fb0` на чтение и запись. Подробные ошибки
  `cannot open fb0`, `failed to get fb0 info`, `failed to mmap framebuffer`
  выводятся через `perror` и могут отсутствовать в `dmesg` даже при
  `gr_init failed`. Реальный доступ к framebuffer и вывод на дисплей в этом
  режиме пока не проверены.

В `/res/values/charger/animation.txt` #1378 включены проценты по центру
и шесть кадров вертикальной батареи; `battery_fail.png` показывает знак
вопроса. Серого круга с молнией среди этих изображений нет. Источник
этого экрана и реальный режим загрузки при низком заряде пока неизвестны.

### Что проверено в ARM64-бинарнике #1378

В [UpdateScreenState](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/healthd_mode_charger.cpp#292)
при уровне 0 и состоянии `UNKNOWN` есть ожидание до 3 с. Перед созданием
`HealthdDraw` вызывается `shouldKeepScreenOn()` (`0x10fa4`).
В исходнике есть запись через `*out_screen_on` у пустого `std::optional`.
В проверенном бинарнике обе части обнуляются (`0x10f74`), callback при
`SUCCESS` меняет только байт значения (`0x12db8–0x12dd0`). Байт наличия
значения остаётся нулём. Проверка на `0x110d0` ведёт к созданию графики,
в том числе при ответе `SUCCESS,false`. Этот вывод относится к конкретной
сборке, при изменении компилятора или исходника её надо проверить заново.

На Samsung `G970FXXSGHWC1` `HIDL_FETCH_IHealth` вызывает `healthd_board_init`
(`0xc648`). В этой реализации указатель обработчика экрана в
`healthd_config + 0x120` обнуляется при инициализации (`0xc170`, `0xc370`).
В `shouldKeepScreenOn` при пустом указателе ветка `0xe018 → 0xe084`
возвращает `NOT_SUPPORTED,true` без дополнительного чтения Health.

При отрицательном результате `gr_init()` конструктор сбрасывает
`graphics_available` (`0x13888–0x138c8`). Объект остаётся созданным,
`redraw_screen()` и `blank_screen()` сразу возвращаются (`0x139b4`,
`0x13a38`), а таймеры продолжают идти. Даже при работающей графике
[отрисовка](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/healthd_draw.cpp#81)
выбирает `draw_unknown()` при `UNKNOWN`, отрицательном уровне или отсутствии
кадров. Для процентов требуется ещё и шрифт с ненулевыми размерами.

## История питания

После обычной загрузки снять [два отчёта](../../README.md#after-the-phone-has-booted-again).
`power_history.py` делает три независимые выборки системного журнала:
события часов, logind и объём журнала (`structured`), выбранные юниты PID 1
(`jobs`) и фиксированные сообщения (`markers`). Проверить `limited` (более
1500 записей на выборку) и `unavailable` (ошибка команды или разбора).
`start_uncertain` означает, что по доступной записи нельзя отличить запуск
от пропуска по условию. Поле `FILE` и текст сообщений в отчёт не переносятся.

Используется обратное чтение `journalctl -r -n`, затем восстановление
порядка внутри `_BOOT_ID` по `monotonic_us`. На systemd 255 прямой `-n`
пропустил окончание `timekeeper` при коррекции часов. При равном времени
сравнивать `seqnum` только внутри одного `seqnum_id`. Ротация файлов может
продолжить счётчик с новым идентификатором. Порядок ключей `boots` ничего
не говорит об очерёдности самих загрузок.

### Почему журнал заканчивается через несколько секунд

В сохранённых журналах №10 у семи из 14 загрузок между началом и концом
запуска `lxc-android-config.service` прошло 0,52–0,76 с. У остальных семи —
6,4–7,2 с. В первой группе (`0ec285c3`, `b5ea9d8f`, `af36d0a4`,
`83c00cfb`, `629fe837`, `0fd9a836`, `bbbc61d6`) отсутствуют ранние
события `console-setup.service`, `ufw.service`, `network-pre.target`,
`systemd-sysext.socket` и `systemd-rfkill.socket`, видимые во второй группе.
У `0fd9a836` и `bbbc61d6` последним записан успешный запуск LXC на 5,166
и 4,626 с. У `0ec285c3` ещё виден старт `timekeeper` на 4,468 с.
В выборках PID 1 по полным `_BOOT_ID` двух последних коротких загрузок
сохранились 192 и 176 записей, начиная с 3,563 и 2,986 с соответственно.
В них нет `Queued start job for default target` или имени `charger.target`.

Такое сочетание согласуется с ранним выходом из `lxc-android-ready:32–39`
при `charger.target`. Этот `ExecStartPost` запрашивает перемонтирование
для чтения, не дожидаясь его завершения. Журнал на userdata может
перестать пополняться, пока Android продолжает работать. На №10 прямой
метки выбора режима нет. Упорядочить последние загрузки помогают два
отдельных признака:

| Предполагаемый порядок | `journal_usage.used_bytes` | Наблюдение |
|---|---:|---|
| `642dc204` | 143 298 560 | Длительный разряд, нет видимой метки критического выключения |
| `0fd9a836` | 205 238 272 | LXC 4,422 → 5,166 с |
| `bbbc61d6` | 213 626 880 | LXC 3,874 → 4,626 с, импорт `pstore:dmesg` |
| `9665fd37` | 222 015 488 | Импорт `pstore:pmsg` на 3,398 с, LXC 3,961 → 10,671 с |

Диапазоны номеров записей в заголовках системных журналов на этих границах
продолжаются без пропусков: 242945 → 242946, 243196 → 243197,
243432 → 243433. Идентификаторы потоков различаются. Оба признака вместе
поддерживают эту последовательность, но не исключают загрузок без записей.

В `642dc204` история UPower закончилась на 0%. На 24,561 с обычной
загрузки `9665fd37` контроллер MAX77705 уже сообщал `raw_soc(55.0)` и
3909 мВ, `sec_bat_get_battery_info` — `SOC(55%)` и `Inow(-200mA)`.
Это согласуется с накоплением заряда до обычной загрузки. Эти значения
не позволяют определить, сколько заряда прибавилось в каждой из коротких
загрузок или какой интерфейс в это время видел пользователь.

В диагностическом standalone после №14 необязательный `ExecStartPre` до
старта LXC выводит одну строку `S10e boot:`. В истории это `early_boot`:

* `generator=charger` — ранняя ссылка `default.target` ведёт на `charger.target`.
  `none` — нет ссылки, `other` — другая цель либо битая ссылка.
* `cmd_mode=charger|prefix|contains|other|multiple|absent` описывает
  `androidboot.mode` в cmdline. `cmd_usb=yes` означает точный
  `androidboot.bootreason=usb`. При неоднозначных кавычках — `unknown`.
  Эти два поля не охватывают bootconfig и DT.
* `lp=1|empty` — ответ Samsung `batt_lp_charging`. `rtc=1` — драйвер
  S2MPS19 переинициализировал RTC в этой загрузке. Сверить с
  `audio.early[].rtc_cleared`, если таймер успел сработать. Недоступные
  значения остаются `unknown`. Соседний `smpl_warn_cnt` сбрасывается
  чтением и в диагностике не используется.

Маркер не меняет цель загрузки. Установленный №10 и релиз №14 его не
содержат. Отсутствие строки после обновления проверить по составу образа,
состоянию LXC и сохранности журнала.

### Четыре даты одной загрузки

`9665fd37`, Ubuntu Touch 24.04, все даты в UTC. В таблице — момент
регистрации в журнале. `target_realtime_us` у timesyncd хранит отдельно
целевое время, указанное самим демоном.

| MONOTONIC, с | REALTIME | Событие |
|---:|---|---|
| 3,324475 | 15.10.2026 15:58:12,622965 | Начало переноса журнала на диск |
| 10,673994 | 15.10.2026 15:58:19,972484 | Начало `timekeeper` |
| 10,684214 | 01.01.2019 12:37:14,002490 | Завершение `timekeeper restore` |
| 11,084740 | 22.12.2026 00:12:43,086078 | `clock_restored` из локального файла |
| 41,551451 | 25.12.2026 19:57:40,748865 | `clock_synced` от NTP |

В DT `s2mps19mfd@00/init_time,*` задано 01.01.2019 12:00:00.
[Timekeeper](https://gitlab.com/ubports/development/core/timekeeper/-/blob/78e7992ca0e22fcf19b8fa77b1d2a958cc6fee8f/timekeeper.cpp#L121)
прибавляет к `rtc0/since_epoch` значение `/data/time/timekeep`, при
ошибке открытия файла — `-1`. Сейчас файла нет; в `2e916dfe` записаны
ошибки создания каталога и записи смещения. Юнит игнорирует ошибки команд
`restore` и `store`. `charger.timekeeper_offset` показывает только метаданные.
`charger.rtc` показывает текущие часы, после NTP они совпадали с системными.

Если файла при `restore` тоже не было, показание RTC соответствовало
2235 с от начальной даты. За вычетом 10,682 с запуска получается около
2224 с до начала обычной загрузки. При непрерывном ходе часов это даёт
приблизительно 19:19:55 и 19:56:59 UTC 25 декабря. Момент подключения
зарядного устройства и причину сброса RTC эти числа не устанавливают.

При автономной зарядке `lxc-android-ready` запрашивает перемонтирование
до `timekeeper`, затем запускается включённый `systemd-timesyncd`. Каталог
`/var/lib/systemd` — bind с userdata, `timesync/clock` существует с
19 декабря. [systemd 255.4](https://github.com/systemd/systemd-stable/blob/v255.4/src/timesync/timesyncd.c#L74)
открывает сохранённый файл с `O_RDWR` и использует его mtime лишь при
успехе. При ошибке нижней границей времени остаётся встроенный
`TIME_EPOCH=1792079892`. Если часы ниже границы, демон прибавляет к ней 1 мкс.

В отдельной ARM64-ВМ проверен тот же `systemd-timesyncd` версии
`255.4-1ubuntu8.19`, что на телефоне и в SYSTEM №14. Без сети, с часами
гостя 01.01.2019 и файлом `0644` владельца `111:113` с mtime 22.12.2026:

| Доступ к файлу | `openat(O_RDWR)` | `clock_settime(CLOCK_REALTIME)` |
|---|---|---:|
| RW | Успех | 1797897600,000001 |
| Только чтение | `EROFS` | 1792079892,000001 |

Проверка охватывает сам демон. Время завершения перемонтирования и запуск
обеих служб в `bbbc61d6` неизвестны. Октябрьские метки Android совместимы
как с исходной датой systemd, так и с её повторным восстановлением.

## pmsg

`charger_pmsg.py` читает `FILE` у `systemd-pstore` только на телефоне.
`collector` — `_BOOT_ID` загрузки, которая сохранила кольцо. В самом
Android pmsg нет `_BOOT_ID`. Включённый в DT `log_pstore` занимает 32 КиБ;
из половины под pmsg после заголовка остаётся 16 372 байта. Проверяются
границы [Android 12L liblog](https://android.googlesource.com/platform/system/logging/+/android-12.1.0_r1/liblog/pmsg_writer.cpp#70).
Разбирается только непрерывная цепочка полных записей до конца буфера.
`unparsed_prefix_bytes` может включать оборванные записи или повреждение.
`ambiguous_boundary` показывает несколько возможных начал записи с одним
концом. Если весь найденный хвост помещается внутри содержимого другой
оборванной записи, этот же флаг сопровождает `no_suffix`: события из
такого хвоста не учитываются. `backsteps` — число откатов REALTIME внутри
разобранной цепочки.
Порядок записи несколькими потоками тоже может отличаться от времени события.

`status=not_found` означает отсутствие совпадения, `no_suffix` — не найден
целый хвост. При `parsed` в `events` попадают только восемь известных меток
из `main` для UID 1000, время, PID и TID. UID/PID/TID в заголовках pmsg
16-битные. Другие сообщения в результат не включаются. Для восьми колец
на №10 разбор дал от 16 до 137 записей. У `bbbc61d6` найден только
`dmesg-ramoops-0.enc.z`. Все пять сохранённых `dmesg` этой серии повреждены
при распаковке. По ним нельзя надёжно установить причину перезапуска.
До первой ошибки zlib в двух других кольцах удалось получить префиксы:
у `28f9992c` 1160 байт с `Panic#2 Part1`, у `83c00cfb` 27 009 байт с
`Oops#1 Part1`. В последнем случае не сошлась контрольная сумма. Оба
фрагмента без подтверждённой целостности. У `bbbc61d6` ошибка произошла
до выдачи первого байта.

### Отключение Type-C в унаследованном журнале

У `9665fd37` импорт pmsg произошёл **до** запуска собственного Android.
Первые 26 байт не разобраны, затем 103 записи за 11,550 с без отката
часов. Это `hwservicemanager` (PID 29), Samsung Health (PID 44) и его
`BatteryDump` (TID 52). Их метки лежат между `TIME_EPOCH+1624,489` и
`TIME_EPOCH+1636,039` с. Вероятный источник — предыдущая загрузка
`bbbc61d6`. При сохранении самой первой привязки часов это примерно
1627–1639 с от её начала. Повторный перевод времени изменит оценку.
Утверждать, что телефон заряжался ровно 27 минут, по pmsg нельзя.

| Время относительно `battery_change`, с | События |
|---:|---|
| −1,508 | Два запроса Thermal в начале неполного буфера |
| −0,166 | `port_change` |
| 0 | `battery_change` |
| +0,004…+0,014 | Четыре запроса Thermal |
| +0,028 | `partner_remove` для `port0-partner` |
| +0,702; +1,341; +1,979; +2,606; +3,241 | Пять групп по три запроса |
| +10,028 | Ещё три запроса, примерно через 10 с после удаления партнёра |

Все 103 записи этой цепочки распознаны. Каждому из 24 `thermal_lookup`
соответствует `thermal_missing`. У 25 `thermal_start_failed` TID идут
подряд от 764 до 788. Первое сообщение об ошибке предшествует первому
видимому запросу на 1,484 мс: начальная группа могла быть обрезана.
В остальных семи доступных кольцах этих меток Thermal нет; у `83c00cfb`
видны `battery_change` и два `udev`. Ни в одном из этих сравнений нельзя
восстановить содержимое вытесненной части кольца.
`sec-thermal-1-0` имеет класс `hal` без `interface`, у Samsung Health
классы `hal charger`. В обычной загрузке Thermal стартовал на 11,046 с.
В этом фрагменте `hwservicemanager` сообщал об отсутствии `ISehThermal`.
В проверенной реализации Health регистрация службы предшествует циклу
опроса. `sehGetHealthInfo_2_1` читает данные батареи (`0xd654`), затем
`updateLrpSysfs` (`0xd65c`) вызывает неблокирующий `tryGetService`
(`0xdad4`). Без Thermal пропускается обновление `battery/lrp` по
температуре корпуса. Возвращается результат Health `SUCCESS`. Проценты
читаются отдельно из `battery/capacity`. Возможное влияние LRP на сам
драйвер зарядки здесь не проверено.

Количество обращений объясняет путь от
[ScheduleBatteryUpdate](https://android.googlesource.com/platform/hardware/interfaces/+/android-12.1.0_r1/health/utils/libhealth2impl/HalHealthLoop.cpp#59)
в #1378 до двух Samsung ELF:

1. `charger` вызывает `update()` (`0x144dc`), служба вызывает реализацию
   (`0x6814`), та читает `sehGetHealthInfo_2_1` (`0xcdc8 → 0xd610`).
2. При успехе служба повторно читает сведения для уведомления подписчиков
   (`0x6864 → 0x7bf0`), даже при пустом списке.
3. `charger` отдельно вызывает `getHealthInfo_2_1()` (`0x14530`), служба
   передаёт вызов (`0x8848`), реализация снова читает сведения (`0xd5bc`).
4. При `power_supply` у Samsung есть и собственный обработчик события
   (`0xae1c → 0x9fa0 → 0x9fe8`). Он может добавить ещё одно чтение.
   Оба цикла имеют свои таймеры. Все обращения к Thermal идут через
   PID/TID 44/44; точный порядок клиентов из pmsg восстановить нельзя.

В [HealthLoop](https://android.googlesource.com/platform/hardware/interfaces/+/android-12.1.0_r1/health/utils/libhealthloop/HealthLoop.cpp#196)
после таймаута `epoll_wait` обновление выполняется перед `Heartbeat`.
При отключении [charger](https://android.googlesource.com/platform/system/core/+/android-12.1.0_r1/healthd/healthd_mode_charger.cpp#518)
сразу перезапускает анимацию и назначает выключение по MONOTONIC через
`ro.product.charger.unplugged_shutdown_time` (по умолчанию 10 000 мс).
При загруженных кадрах и неотрицательном уровне каждый цикл без кабеля
занимает `3000 / 5 = 600` мс плюс обработку. После пятого таймаута экран
гаснет. При отсутствии кадров или отрицательном уровне интервал 2000 мс.
У режима `no_ui` своих экранных таймеров нет.

Этот ритм согласуется с работой UI-ветви charger и отключением кабеля.
В буфере нет прямого сообщения о выводе процентов, результате `gr_init`
или выполнении выключения. Таймеры сами по себе не подтверждают ни одно
из этих событий.

### Что происходит при выключении

Если питание вернётся, `charger` отменяет таймер. Иначе при наступлении
срока он вызывает `reboot(RB_POWER_OFF)` (`0x11550–0x1155c`). В дочернем
PID namespace это завершает контейнерный init со статусом `SIGINT`;
запрос перезагрузки даёт `SIGHUP` (дифф `cf3f89214ef6`). В Ubuntu LXC
5.0.3 `SIGHUP` выбирает `reboot`, обычная остановка и `SIGINT` — `stop`.
`stop` возможен и при других завершениях контейнера.

В `/var/lib/lxc/android/post-stop.sh` на `charger.target` значение
`LXC_TARGET=stop` ведёт к `systemctl poweroff -f`, остальные варианты —
к `systemctl reboot -f`. Скрипт намеренно заканчивается с кодом 1 для
предотвращения перезапуска контейнера. Один `-f` отправляет запрос PID 1
хоста напрямую, минуя logind и обычную остановку юнитов. Поэтому в этой
ветви метка `shutdown_request:power-off` необязательна. При
[критическом разряде в обычной Ubuntu](../sleep/README.md) ожидается
путь через logind. Даже там метку запроса проверять вместе с `dry_run`,
отменой и ошибками: она предшествует фактическому выполнению.

Сохранённый LineageOS 23.2 использует отдельный `vendor.charger` с
`android.hardware.health-service.samsung --charger` и запускает свой
Power HAL. Это другая конфигурация. Её ресурсы и права `/dev/graphics/fb0`
нельзя переносить на связку One UI Android 12 и Halium #1378 без проверки.
