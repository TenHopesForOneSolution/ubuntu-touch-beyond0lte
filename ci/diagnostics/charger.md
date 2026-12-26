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

## Что сравнивать в отчёте

1. `charger.cmdline`, `charger.bootconfig` и `charger.default_android_dt`.
   Отчёт сохраняет только выбранные параметры. При `androidboot.android_dt_dir`
   стандартный каталог может не совпадать с используемым. `null` у входа
   означает отсутствие файла или доступа. Пустой список — нет выбранных
   параметров в прочитанном файле.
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
