# PurBridge — плагин Пур для Tricky Towers (`PUR\tricky_towers`)

C#-плагин для BepInEx 5 (`PurBridge.dll`), который добавляет Пур как второго игрока (виртуальный геймпад + ИИ-планировщик) и поднимает локальный HTTP-сервер на `http://127.0.0.1:7777` для связи с ядром `PUR` (`../pur/tricky.py`).

## Сборка и установка в игру

Запусти `build.bat` — он скомпилирует `src/*.cs` с вшитыми ассетами (`src/art/`, `res/pur03/`) через .NET Framework `csc.exe` в `dist/PurBridge.dll` и автоматически скопирует DLL в `BepInEx\plugins\PurBridge\PurBridge.dll` папки игры (`TRICKY_GAME_DIR`).
