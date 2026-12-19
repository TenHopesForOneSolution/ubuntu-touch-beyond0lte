Для диагностического образа в `ci/images.sh` после распаковки rootfs:

```bash
sudo install -Dm755 ci/gps/gnss-status "$root/usr/libexec/beyond0lte-gnss-status"
```

На Ubuntu Touch запустить `sudo /usr/libexec/beyond0lte-gnss-status 300`,
затем открыть приложение с PositionSource под открытым небом. Нужен root для
чтения Android logcat другого UID. Скрипт не запускает GNSS, не очищает журнал
и не сохраняет его. В конце печатает счётчики за окно наблюдения.

- `start` — попытка запуска, не результат HAL. Ошибки `SetCallback` и
  `setPositionMode` указывают на проблемы при инициализации HIDL.
- `gnssSvStatusCb > 0`, `sv_samples = 0`: проверить регистрацию обработчика
  `sv_status_cb` в compat. При `sv_samples > 0`, `sv_max = 0` сам HAL передавал
  пустые списки. При `sv_max > 0` и устойчивом `lomiri=active sv=0` проверять
  передачу между compat и Lomiri с учётом интервала опроса.
- `gnssLocationCb` считает вызовы, не проверяет валидность фикса. `gnssNmeaCb`
  считает только уведомления. Если даже `start` и `set_gps_service_callbacks`
  нулевые, проверить доступность логов и начало окна до запуска клиента.
