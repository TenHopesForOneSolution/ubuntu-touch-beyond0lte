# S10e: проверка suspend без установки на телефон

Из корня OS repo, при уже подключённом ADB:

```sh
adb -s RF8MB2YTZHH shell 'python3 -B -' < ci/sleep/snapshot.py
```

Это разовый снимок от `phablet`. Скрипт читает счётчики и журнал,
запрашивает статистику Android и ищет службы через libgbinder. Не требует
root, таймера или интеграции в образ. Не читать `/sys/power/wakeup_count`
для снимка: чтение может блокироваться до освобождения источников.

## Замер без USB

При достаточном заряде и подключённом USB запустить временную службу
текущего пользователя из корня репозитория. До отключения проверить, что
в журнале есть `armed` с текущим `boot_id`. Отключить беспроводную зарядку.

```sh
adb -s RF8MB2YTZHH shell -T '
    export XDG_RUNTIME_DIR=/run/user/$(id -u)
    export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
    systemd-run --user --unit=s10e-idle-check --collect --expand-environment=no \
        --description="S10e USB and sleep measurement" \
        -p RuntimeMaxSec=5400 -p StandardOutput=journal -p SyslogIdentifier=s10e-idle-check \
        /usr/bin/python3 -B -u -c "$(cat)" --monitor
' < ci/sleep/idle.py
adb -s RF8MB2YTZHH shell 'journalctl -b -t s10e-idle-check -o cat --no-pager -n 1'
```

Погасить экран, вынуть кабель на 3–5 минут, подключить обратно и
разблокировать. Сразу снять журнал и статистику:

```sh
adb -s RF8MB2YTZHH shell 'journalctl -b -t s10e-idle-check -o cat --no-pager -n 5'
adb -s RF8MB2YTZHH shell 'python3 -B -' < ci/sleep/snapshot.py
```

Наблюдатель реагирует на сигналы UPower и события `power_supply` от ядра
и udev, проверяет состояние USB в sysfs и завершает работу после подключения.
Ограничение времени службы — 90 минут.
Снимки `settled` и `idle` запланированы через 6 и 75 секунд активного
времени. Они не будят аппарат и могут отсутствовать, если он уснул.
Сравнивать `suspended_s`, `success`, `fail`, `failed_freeze` и счётчики
Android между `unplugged` и `reconnected` в пределах **одного** `boot_id`.
Событие подключения может прийти до обновления всех свойств UPower.
Без кабеля после стабилизации ожидаются `online.usb=0`, все `line_online`
ложны, `on_battery=true`, `DisplayDevice.State=2` (разряд). Несовпадение
зафиксировать до любых ручных обновлений UPower. `uevents.kernel` и
`uevents.udev` считают `change` отдельно по устройствам. Если есть события
`battery`, сравнить число `usb` и `upower.line_updated.line_power_usb`
до и после отключения. `uevents.error` означает, что замер событий неполон.
Для оценки расхода в процентах за час нужен более продолжительный интервал.

В образах с диагностикой посмотреть `journalctl -b -u beyond0lte-audio.service
-o cat --no-pager`. Пример ожидаемой строки: `SystemSuspend pid=4495
visible_fds=15 state=yes wakeup_count=yes` (PID и число дескрипторов зависят
от запуска). Android 12 может зарегистрировать Binder-службу даже при ошибке
открытия этих двух узлов. Проверка читает только цели ссылок `/proc/PID/fd`.
При `visible_fds=0` вывод о наличии дескрипторов делать нельзя.

## Наблюдения build-5, 25.12.2026

* `suspend_control_internal`, AIDL IPower и HIDL ISystemSuspend теперь
  находятся через libgbinder. В двух загрузках исчезли ошибки поиска и
  чередование `Turning bluetooth on/off`. При погасшем экране `repowerd`
  и DECON освобождали блокировки. В `dmesg` при попытке заснуть с кабелем
  были активны `sec-battery-monitor`, `usb_notify` и `dwc3-otg`. Два
  последних источника отсутствовали в `/sys/class/wakeup`.
* В прошлой загрузке заряд снизился с 78 до 0% за 52 ч 39 мин
  (1,48 процентного пункта в час). Разброс разности реального и монотонного
  времени за 1 086 точек системного журнала — около 41 мкс. Признаков
  длительного сна нет. Таймауты [PulseAudio и ABOX](../audio/README.md)
  совпадают с этим интервалом; их вклад в расход пока не измерен.
* По файлу `/var/lib/upower/history-charge-12.dat` 2% достигнуты 22 декабря
  в 01:23:00, 0% — в 02:16:52 (+03). `history-rate-12.dat` содержит
  записи до 03:12:17. Фильтровать строки `unknown` и учитывать смену
  идентификатора истории между загрузками. Предупреждение Ayatana на 2%
  само по себе не подтверждает, что UPower отправил запрос выключения.

## Критический заряд и события питания

UPower 1.90.3 обновляет `LinePower` по событиям соответствующего источника.
При `Online=true` хотя бы у одного входа он снимает предупреждение с
`DisplayDevice`, даже если батарея сообщает `Discharging`. repowerd также
учитывает `OnBattery`. В прошлой загрузке нет снимка этих свойств на 2%,
поэтому пропуск события остаётся гипотезой.

`72-beyond0lte-power.rules` на `change` батареи читает `online` отдельных
входов `usb`, `ac` и `wireless`. `battery/online` у Samsung обозначает тип
кабеля (при USB наблюдалось `4`). При первом чтении и при переходах 0/1
правило просит ядро отправить `change` для соответствующего входа. Оно
хранит последние значения в `/run/udev`, не меняет параметры зарядки
и не запускает таймер. События самих входов через правило не проходят.

В изолированной проверке с udev 255, UPower `1.90.3-1`, конфигурацией
rootfs #200, UMockdev и фиктивным login1 на отдельной D-Bus:

| Сценарий 3 → 2% | Результат |
|---|---|
| Штатное отключение USB | `PowerOff(false)` через 19,8 с |
| Только `battery`, без события `usb` и без правила | `OnBattery=false`, запроса нет |
| Только `battery`, с воспроизведением событий правила | `OnBattery=true`, `PowerOff(false)` через 20,7 с |
| Возврат USB или беспроводной зарядки до таймера | Запрос отменён |

`udevadm test` проверял правила на имитации sysfs, а UMockdev доставлял
получившиеся события в UPower. Отдельно воспроизвести переходы udev можно
на Linux с bubblewrap: `sh ci/sleep/test-udev.sh`. Тест использует временные
`/sys` и `/run` и не обращается к системной D-Bus. На телефоне проверять переходы питания
при обычном заряде, включая зарядку при выключенном аппарате. Не разряжать
телефон до нуля для проверки порога.

## Наблюдения build4, 19.12.2026

* `s2idle [deep]`, но за первые ~21 мин разность BOOTTIME и MONOTONIC
  около нуля, Android `suspend attempts: 0`, ядро `success=fail=0`.
  До проверки драйверов нужно подтвердить саму попытку suspend.
* В журнале `repowerd` 2025.09 на 103, 130, 474, 1052 с и 11 раз в
  предыдущей длительной загрузке (`-3` на момент проверки):
  `HidlSystemPowerControl: SuspendControlServiceInternal service not available`.
  Android API 32, `system_suspend=running`, `service list` и `dumpsys`
  видят `suspend_control_internal`. На стороне UT libgbinder 1.1.52
  возвращает `-2147483647` для него, `suspend_control` и AIDL IPower;
  HIDL ISystemSuspend доступен (status 0). В `/etc/gbinder.conf` только
  комментарии, `/etc/gbinder.d` пуст. При явном выборе ServiceManager
  `aidl3` и RPC `aidl4` через `gbinder_servicemanager_new2` все три AIDL
  запроса на телефоне успешно завершились со статусом 0. В образ добавлен
  профиль для `/dev/binder`. Проверить также остальных клиентов Binder.
* С 42-й секунды `bluebinder` многократно пишет `Turning bluetooth off/on`
  вперемежку с `URfkill: device_changed_cb: bcm43xx Bluetooth` (~470
  сообщений переключения за минуту). В загрузке `-3` такого цикла нет,
  но ошибка repowerd есть. Проверять отдельно. Подсчёт по журналу —
  нижняя граница при ограничении частоты логов.
* Во время снимка USB online, батарея Charging, подсветка 316, активны
  repowerd и DECON. Активность WLAN периодическая. Такие снимки сами
  по себе не доказывают удержание блокировки при погасшем дисплее.

## Критерии для следующего образа

Сравнить два снимка с одинаковым boot_id до и после обычного периода
простоя. Для AIDL и HIDL ожидаются `True status 0`, без новых ошибок
поиска в repowerd. Проверить, прекратилось ли чередование Bluetooth.
При разрешённом политикой сне должны вырасти `suspend attempts`,
`success` и `suspended_s` (разность часов, возможна погрешность в мкс).
Если растёт `fail`, смотреть `last_failed_*`; при частых коротких снах —
`last_resume_reason`, `short suspends` и дельты `WAKEUP COUNT`.
Время источников перекрывается, суммировать его нельзя. При подключённой
зарядке по `current_now` и процентам нельзя оценить автономный разряд.
