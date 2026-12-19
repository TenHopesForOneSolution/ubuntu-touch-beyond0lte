"""Run sudo python3 ci/locale-ru.py "$root" on extracted rootfs before mkfs.

Requires GNU gettext on the builder. Only supplement Russian catalogs;
the session language and upstream translations always take precedence.
"""

import gettext
import json
from pathlib import Path
import subprocess
import sys
import tempfile


# Exact runtime i18n.tr / I18nd.tr keys in rootfs 200, including concatenated
# QML literals that the upstream message extractor split at the first '+'.
translations = {
    "lomiri": {
        "Stages": "Области экрана",
        "Shows or hides the side stage.": "Показать или скрыть боковую область.",
        "Moves app between main stage and side stage.":
            "Переместить приложение между основной и боковой областями.",
    },
    "lomiri-system-settings-system-update": {
        "Check for updates": "Проверить наличие обновлений",
        "Daily": "Ежедневные сборки",
        "Unknown series": "Неизвестная серия",
        "Upgrade": "Обновить систему",
    },
    "lomiri-system-settings": {
        "Press to show": "Нажмите, чтобы показать",
        "Advanced settings": "Дополнительные настройки",
        "Available devices:": "Доступные устройства:",
        "Paired devices:": "Сопряжённые устройства:",
        "Use USB for:": "Режим USB:",
        "Charging only": "Только зарядка",
        "File transfer": "Передача файлов",
        "USB tethering": "USB-модем",
        "Gateway": "Шлюз",
        "Netmask": "Маска сети",
        "WPA3 Personal": "WPA3 Персональный",
        "Calendar": "Календарь",
        "Calendar reminder sound:": "Звук напоминаний календаря:",
        "Calendar sound": "Звук календаря",
        "Events": "События",
        "Show week numbers": "Показывать номера недель",
        "Include alarms": "Включать будильники",
        "Show in indicator:": "Показывать в индикаторе:",
        "On desktop mode:": "В режиме рабочего стола:",
        "System sounds": "Системные звуки",
        "Custom sounds": "Пользовательские звуки",
        'Use the "+" button to import new sound': "Нажмите «+», чтобы добавить звук",
        "Screenshot editor": "Редактор снимков экрана",
        "Allow editing screenshots when pressing Vol+ & Vol-.":
            "Разрешить редактирование снимков экрана при одновременном нажатии обеих кнопок громкости.",
        "Hide notifications content": "Скрывать содержимое уведомлений",
        "Circle pattern": "Цифры по кругу",
        "PIN or password": "ПИН-код или пароль",
        "Please enter your PIN or password to continue": "Для продолжения введите ПИН-код или пароль",
        "Error": "Ошибка",
        "About encryption on your device:": "О шифровании на устройстве:",
        "Encrypt device": "Зашифровать устройство",
        "Encryption (Experimental)": "Шифрование (экспериментальная функция)",
        "Encryption is enabled.": "Шифрование включено.",
        "Encrypting device, please don't close this window.": "Идёт шифрование устройства. Не закрывайте это окно.",
        "Encryption failed. Please try again later.": "Не удалось зашифровать устройство. Повторите попытку позже.",
        "Setup failed, please try again later.": "Не удалось выполнить настройку. Повторите попытку позже.",
        "Disabling autologin failed. Please report this incident to the developers.":
            "Не удалось отключить автоматический вход. Сообщите об этом разработчикам.",
        "Storage is low. Please make available space by removing unnecessary files and try again.":
            "Недостаточно места. Удалите ненужные файлы и повторите попытку.",
        "Migration failed. Please make available space by removing old files and try again.":
            "Не удалось перенести данные. Удалите старые файлы и повторите попытку.",
        "Cleanup failed. This might indicate that migration has succeeded. Please reboot the device.":
            "Не удалось выполнить очистку. Возможно, данные уже перенесены. Перезагрузите устройство.",
        "Ending phase failed. Please reboot the device manually.":
            "Ошибка на завершающем этапе. Перезагрузите устройство вручную.",
        "• Encryption protects against access to phone data when the phone is connected to a PC or other device.":
            "• Шифрование защищает данные телефона от доступа при подключении к компьютеру или другому устройству.",
        "• Encryption requires a PIN or passphrase to be set. Please set a PIN or passphrase before continuing.":
            "• Для шифрования нужен ПИН-код или парольная фраза. Задайте их перед продолжением.",
        "• This device generation doesn't support encryption and container technologies with user data access at the same time. "
        "Beware that this will break technologies like Waydroid and Docker in certain ways.":
            "• На устройствах этого поколения шифрование несовместимо с контейнерами, имеющими доступ "
            "к данным пользователя. Некоторые функции Waydroid и Docker перестанут работать.",
        "• Data will be migrated to encrypted storage. The device needs some free space for this migration. "
        "Please make room by deleting files and backing them up to another place. "
        "Ensure that you have enough free space available before proceeding with the encryption process.":
            "• Данные будут перенесены в зашифрованное хранилище. Для этого нужно свободное место. "
            "Сохраните резервные копии файлов в другом месте и удалите оригиналы с устройства. "
            "Перед началом шифрования убедитесь, что свободного места достаточно.",
    },
}


def catalog(path):
    with path.open("rb") as stream:
        return gettext.GNUTranslations(stream)._catalog


def supplement(path, entries):
    original = catalog(path)
    missing = {key: value for key, value in entries.items() if key not in original}
    print(f"{path.name}: +{len(missing)}")
    if not missing:
        return
    po = subprocess.check_output(["msgunfmt", path], encoding="utf-8")
    for key, value in missing.items():
        po += f"\nmsgid {json.dumps(key, ensure_ascii=False)}\n"
        po += f"msgstr {json.dumps(value, ensure_ascii=False)}\n"
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        output = Path(tmp) / path.name
        subprocess.run(["msgfmt", "--check", "-o", output, "-"], input=po.encode(), check=True)
        if catalog(output) != original | missing:
            raise ValueError(f"Unexpected catalog changes: {path}")
        output.chmod(0o644)
        output.replace(path)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1] or Path(sys.argv[1]).resolve() == Path("/"):
        sys.exit("Usage: python3 ci/locale-ru.py STAGING_ROOT")
    directory = Path(sys.argv[1]) / "usr/share/locale/ru/LC_MESSAGES"
    for domain, entries in translations.items():
        supplement(directory / f"{domain}.mo", entries)
