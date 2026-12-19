# S10e build4 — proximity (экспериментально)

На G970FXXSGHWC1 `prox_probe=1`, AMS TMD4910 виден как IIO
`proximity_sensor`. Запущен Multi-HAL 2.0, но SensorFW 0.15.2 с
`hidlproximityadaptor` сообщает `HYBRIS CTL invalid sensor type: 8`.
В `sensors.sensorhub.so` у TMD4910 handle 8, **type 65592**,
`com.samsung.sensor.physical_proximity`, maxRange 8 см, flags 3
(wake-up, on-change). Это частный тип Samsung. В таблице расстояний
`ProximitySensor::readEvents` — 8, 0, 4 см. Изменяем тип в двух
дескрипторах и шаблоне событий, а также общий stringType. Сохраняем
расстояния, handle, touch/hover/pocket и ALS (type 5 уже есть).

## Проверка без установки

```sh
adb -s RF8MB2YTZHH pull /vendor/lib64/sensors.sensorhub.so /tmp/opencode/s10e-build4-sensors.so
python3 ci/proximity/proximity.py --check /tmp/opencode/s10e-build4-sensors.so
```

Ожидается `289eea3090797d27cb9f2566e9dc3f9fdc46d106587d5c6e99a208c741d56961`.
Режим `--check` работает в памяти. Это проверка формата, функциональность
на устройстве требует проверки в следующем образе.

## Установка через `ci/images.sh` только для beyond0lte

Перед запуском LXC скрипт проверяет SHA-256 исходного HAL, создаёт
временную копию в `/run` и монтирует её поверх файла на время загрузки.
EROFS vendor остаётся исходным. При другом хеше скрипт завершится
с ошибкой в журнале, systemd продолжит запуск контейнера.
Откат — исключить эти две установки из следующего образа и перезагрузить
с ним устройство. Не запускать `--overlay` вручную на работающем телефоне.

## Приёмка после загрузки тестового образа

```sh
adb -s RF8MB2YTZHH shell 'journalctl -b -u lxc-android-config -u sensorfwd --no-pager | grep -Ei "proxim|invalid sensor|overlay|traceback"'
adb -s RF8MB2YTZHH shell 'sha256sum /vendor/lib64/sensors.sensorhub.so /var/lib/lxc/android/rootfs/vendor/lib64/sensors.sensorhub.so'
adb -s RF8MB2YTZHH shell 'getprop init.svc.vendor.sensors-hal-2-0-multihal'
```

Оба хеша должны совпасть с результатом `--check`, HAL — `running`,
ошибок type 8 и `proximitysensor instantiation failed` быть не должно.
Во время обычного звонка через разговорный динамик несколько раз
поднести телефон к уху и отвести: экран гаснет и снова включается.
Проверить также восстановление экрана после отбоя, автояркость и поворот.
Если тип появился, но экран не включается, проверить обработку промежуточного
расстояния 4 см в SensorFW и логи repowerd.
