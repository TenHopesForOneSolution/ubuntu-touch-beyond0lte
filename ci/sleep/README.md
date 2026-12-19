# S10e: проверка suspend без установки на телефон

Из корня OS repo, при уже подключённом ADB:

```sh
adb -s RF8MB2YTZHH shell 'python3 -B -' < ci/sleep/snapshot.py
```

Это разовый снимок от `phablet`. Скрипт читает счётчики и журнал,
запрашивает статистику Android и ищет службы через libgbinder. Не требует
root, таймера или интеграции в образ. Не читать `/sys/power/wakeup_count`
для снимка: чтение может блокироваться до освобождения источников.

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
