# ArcTree и ArcRePack в Windows

Установка для текущего пользователя без прав администратора. Скачайте
`ArcTree-<версия>-Windows.zip` в разделе Assets [последнего выпуска](https://github.com/Prevalex/ArcTree/releases/latest).
Сверьте `Get-FileHash .\ArcTree-0.1.2-Windows.zip` с SHA-256 в описании выпуска,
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

## Локальная версия

С версии 0.1.5 параметр `--version` выводит сведения только о запущенной
копии. Его указывают отдельно, без путей и других параметров. В cmd.exe
и PowerShell вывод для трёх установок одной версии выглядит так.

~~~text
> arctree --version
ArcTree 0.1.5 (Python, pipx)
> arcrepack-py --version
ArcRePack 0.1.5 (Python, Windows ZIP)
> arctree-ps --version
ArcTree 0.1.5 (PowerShell, Windows ZIP)
~~~

При запуске скрипта PowerShell прямо из распакованного ZIP выводится
`portable`. При запуске из исходников обе реализации показывают
`source` и описание Git, включая `-dirty` при локальных изменениях. Если
версию определить невозможно, выводится `unknown`.

## Обновление из GitHub Releases

С версии 0.1.4 в обычной командной строке Windows и PowerShell работают
два отдельных параметра. Перед обновлением завершите задания архивации.

| Установка | Проверить наличие обновлений | Обновить обе программы |
|---|---|---|
| pipx | `arctree --check-update` | `arctree --update` |
| Python из ZIP | `arctree-py --check-update` | `arctree-py --update` |
| PowerShell из ZIP | `arctree-ps --check-update` | `arctree-ps --update` |

В любой строке можно заменить `arctree` на `arcrepack`, сохранив суффикс.
Команда проверяет только свою установку. При `--check-update` ZIP не скачивается.
Оба параметра передаются без путей и других опций. Команда ждёт завершения
обновления и возвращает его код выхода. Для вызова скрипта обновления Python
использует штатный Windows PowerShell.

### Все установки и переход со старых версий

В PowerShell из любого каталога вызовите команду по имени, без `.\`.
Её устанавливает pipx с версии ArcTree 0.1.3 и установщик Windows с версии
0.1.2. Каталог команд должен быть в PATH. Для pipx при необходимости
выполните `pipx ensurepath` и перезапустите терминал.

```powershell
Update-ArcTree.ps1 -CheckOnly
Update-ArcTree.ps1
Update-ArcTree.ps1 -Edition Pipx
```

Для первого обновления pipx 0.1.0–0.1.2 или Windows ZIP 0.1.1 выполните
`.\Update-ArcTree.ps1` из распакованного актуального комплекта. При нескольких
установках `Get-Command Update-ArcTree.ps1 -All` покажет все копии в порядке
поиска. Каждая удаляется вместе со своей установкой.

Первая команда только показывает версии.
Без параметров обновляются все найденные установки. `-Edition Python` и
`-Edition PowerShell` выбирают конкретную версию Windows, `Both` — обе без pipx.
Для другого каталога укажите `-Root D:\Tools\ArcTree`. При явном `-Root`
pipx включается только с `-Edition All` или `-Edition Pipx`.

Скрипт проверяет последний стабильный выпуск, пропускает актуальные и более
новые версии, скачивает один ZIP и файл `.sha256`. Перед распаковкой он сверяет
оба файла с хешами GitHub и ZIP с контрольной суммой из файла. Источник доверия
для всех трёх проверок — один репозиторий. Сборки разработки и неопознанные
версии обновляйте вручную.

Для pipx нужен `pipx.exe` в PATH и стандартное окружение `arctree` с backend
pip. Поддерживается и прежняя запись `arctree[tar-zst]==0.1.0`. Сохраняются
extra и команды без суффиксов. Установки из Git, пользовательские пути и
окружения с явным `pipx pin` пропускаются. Установщик Windows и pipx
обновляются по очереди. При сбое pipx уже обновлённые версии Windows
остаются на месте. После устранения причины повторите команду.

## Обновление из локальной копии и удаление

Распакуйте новый установочный ZIP в новую папку или обновите рабочую копию
Git. Выполните из неё нужную команду для версий Windows.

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
