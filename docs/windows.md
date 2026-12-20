# ArcTree и ArcRePack в Windows

Установка для текущего пользователя без прав администратора. Скачайте
`ArcTree-<версия>-Windows.zip` в разделе Assets [последнего выпуска](https://github.com/Prevalex/ArcTree/releases/latest).
Сверьте `Get-FileHash .\ArcTree-0.1.1-Windows.zip` с SHA-256 в описании выпуска,
подставив нужную версию. Распакуйте ZIP в отдельную папку или используйте рабочую копию Git. Запустите
PowerShell из этой папки. Для выполнения скриптов и локальной сборки нужны
разрешение на запуск кода и штатный компилятор .NET Framework 4.x.

| Версия | Что установить заранее | Команды |
|---|---|---|
| Python | Python 3.12.10+ с pip | `arctree-py`, `arcrepack-py`, `arctree-rename-slash-py` |
| PowerShell | PowerShell 7.6 с `pwsh.exe` в PATH и доступным `Add-Type` | `arctree-ps`, `arcrepack-ps`, `arctree-rename-slash-ps` |

Сам установщик работает и в Windows PowerShell 5.1. Для одной версии достаточно
её зависимостей. Для RAR, 7z и ZIP отдельно добавьте в `PATH` соответствующие
`Rar.exe`, `7z.exe` и `PkZipC.exe`. Для чтения RAR при перепаковке нужен 7z.

## Установка

```powershell
.\Install-ArcTree.ps1 Install
.\Install-ArcTree.ps1 Status
```

По умолчанию устанавливаются обе версии. Для выбора одной добавьте к команде
`-Edition PowerShell` или `-Edition Python`. При необходимости укажите
`-PythonExe 'C:\Python314\python.exe'`. Для записи `tar.zst` в Python добавьте
`-TarZst` при установке или обновлении. pip загрузит zstandard. В PowerShell
для этого нужна `libzstd.dll` в PATH или в `%ProgramFiles%\Git\mingw64\bin`.

Из Git pip собирает пакет локально, для получения инструментов сборки нужен
доступ к индексу пакетов. Установочный ZIP уже содержит wheel. Обычный
GitHub Source code ZIP не содержит ни wheel, ни истории Git для определения версии.

Команды действуют сразу в вызвавшей скрипт сессии PowerShell. Для других окон
перезапустите терминал. Вызовы из любого каталога сохраняют текущую папку.

```powershell
arctree-ps backup -h
arctree-py backup .\Data E:\Backup -a 7z --incremental --dry-run
arcrepack-ps -h
arcrepack-py -h
```

Архивы, состояние и свой JSON храните отдельно от программы. Обе версии используют
встроенные профили или явный `--config FILE`. pipx и команды без суффикса
управляются отдельно.

## Обновление и удаление

Завершите запущенные задания. Для обновления распакуйте новый установочный ZIP
в новую папку или обновите рабочую копию Git. Выполните из неё нужную команду.

```powershell
.\Install-ArcTree.ps1 Update
.\Install-ArcTree.ps1 Uninstall -Edition PowerShell
.\Install-ArcTree.ps1 Uninstall
```

`Update` обновляет только установленные версии из текущего комплекта,
сохраняя выбранный интерпретатор Python и extra. Повторный `Install` также
переустанавливает выбранные версии. Для удаления подходит любой совместимый
комплект. Удаляются файлы выбранных версий и добавленные установщиком записи
пользовательского PATH. При изменённых или посторонних файлах операция
останавливается. Сохраните свои файлы отдельно и восстановите исходный состав.

По умолчанию программы живут в `%LOCALAPPDATA%\Programs\ArcTree`.
Для другого расположения передавайте один и тот же `-Root D:\Tools\ArcTree`
во всех командах. Чтобы оставить PATH без изменений, каждый раз добавляйте
`-NoPath` и запускайте, например, `D:\Tools\ArcTree\PowerShell\bin\arctree-ps.exe`.

## Сборка установочного ZIP из Git

В окружении с Python и пакетом `build` выберите новое имя выходного файла.

```powershell
python scripts/windows/build_bundle.py dist/ArcTree-Windows.zip
python scripts/windows/test_installer.py dist/ArcTree-Windows.zip
```
