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
   части `dmesg`. Искать выбор Health HAL или встроенной реализации, ожидание
   уровня батареи, `gr_init failed`, ошибки изображения и шрифта, рисование
   процентов, отключение питания. Строки между метками `LAST KMSG` и
   `END LAST KMSG` пропускаются. Пустой словарь не исключает раннего запуска.
   `android_signals` учитывает также падения charger и Samsung Health.
5. Сверить `charger.battery.status`, `capacity`, `voltage_now` (мкВ),
   `temp` (десятые доли °C) и `charger.online` для USB, AC и wireless.
   На этом Samsung `charger.battery.online` — код типа подключения.
   Для питания от ноутбука наблюдалось `4`, при этом `usb/online=1`.

В обычной загрузке `9665fd37` работали `graphical.target` и Samsung Health.
У Android DT были только `compatible` и `name`, `/proc/bootconfig`
отсутствовал, `ro.bootmode=unknown`, `ro.boot.bootreason=reboot`. Это
наблюдение не определяет, что произошло при подключении разряженного S10e.

В `/res/values/charger/animation.txt` #1378 включены проценты по центру
и шесть кадров вертикальной батареи; `battery_fail.png` показывает знак
вопроса. Серого круга с молнией среди этих изображений нет. Источник
этого экрана и реальный режим загрузки при низком заряде пока неизвестны.
