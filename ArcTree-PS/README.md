# ArcTree-PS

Самостоятельные ArcTree, ArcRePack и RenameArchiveSlash для PowerShell 7.6.
Архивы и состояние можно поочерёдно обрабатывать [Python-версией](../README.md)
и этими скриптами на той же системе с теми же путями и профилями.

## Запуск в Windows

Для установки в пользовательский `PATH` выполните из корня репозитория
`.\Install-ArcTree.ps1 Install -Edition PowerShell`. Команды `arctree-ps`,
`arcrepack-ps` и `arctree-rename-slash-ps` доступны из любого каталога.
[Установка рядом с Python, обновление и удаление](../docs/windows.md).

Выполняйте команды из корня репозитория. Папка назначения должна существовать
вне исходного дерева. Замените `D:\Data` и `E:\Backup` своими путями.

```powershell
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 --version
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 --version
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup -h
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup D:\Data E:\Backup -a 7z --incremental --dry-run
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 backup D:\Data E:\Backup -a 7z --incremental
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 status E:\Backup --report D:\report.txt
pwsh -NoProfile -File .\ArcTree-PS\ArcTree.ps1 archive cleanup E:\Backup --unfinished --dry-run
```

Для [шифрования](../README.md#шифрование) добавьте после путей `--password`
для скрытого запроса, `--password "Example password"` для явного ввода
или `--password-file FILE`. ArcTree скрывает значение в журнале. Явный
текст остаётся видимым в аргументах процесса и может сохраниться в истории оболочки.

Для нескольких источников передайте `"@D:\Config\ArcTree.lst"` вместо папки.
Работают [исключения](../README.md#исключения), `--group-size`, `--group-depth`,
`--verify-content`, `--fft`, `--rebuild`, оба стиля имён и
[шифрование](../README.md#шифрование). Для старых имён с разделителем `∕`
сначала выполните `pwsh -File .\ArcTree-PS\RenameArchiveSlash.ps1 E:\Backup --dry-run`.
После проверки плана повторите команду без `--dry-run`.

### Состояние и восстановление

После первого инкрементального запуска используйте `--incremental` или опцию,
которая его включает. Чтобы проверить переход с Python, повторите прежнюю
команду с теми же параметрами, заменив `arctree` на `pwsh -File .\ArcTree-PS\ArcTree.ps1`
и добавив `--dry-run`. Для неизменившихся архивов ожидается `[SKIP]`.
Обратный переход проверяется так же. Одновременную запись блокирует
`.arctree-state.lock`.

Обе программы проверяют поколения и SHA-256 файлов `.arctree-state.json`
и `.arctree-state.json.bak`. Сбой обеих копий или конфликт одного поколения
останавливает операцию с кодом `108`. Исправление пары и обновление версии 1
выполняются только при записи. Подробности и коды возврата приведены в
[общем руководстве](../README.md#повторные-и-инкрементальные-запуски).

При записи PowerShell повторно читает обе копии под блокировкой. Только при
полном совпадении байтов он использует прежний результат разбора и проверки.
Перед изменением состояния эта связь сбрасывается. Размер и время изменения
файла для такого сравнения не используются.

При инкрементальном запуске [планировщик](modules/BackupPlan.ps1) заново
[обходит источник](modules/BackupCodec.cs) перед удалением устаревших архивов.
С `--verify-content` оба прохода вычисляют SHA-256 выбранных файлов.
Итоговое сравнение строгое даже с `--fft`. При расхождении планов ArcTree
сохраняет устаревшие архивы и возвращает код `109`.

Одиночный файл `.7z.001` проверяется напрямую, если в индексе нет других
кандидатов. ArcTree по-прежнему сравнивает весь набор томов с состоянием.
Если раньше был и `.002`, а теперь он отсутствует, `--incremental --dry-run`
покажет `REBUILD` для этого архива.

После ошибки сначала проверьте `status` и план `archive cleanup --unfinished --dry-run`.
Для подтверждённо устаревшей локальной блокировки добавьте `--force`.
После проверки повторите без `--dry-run`. Неопределённые данные сохраняются
в [карантине](../README.md#очистка-незавершённых-операций) с `manifest.json`.

### Перепаковка

```powershell
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 -h
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.zip result.7z
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.7z result.rar --input-password --password
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.7z.001 result.rar --input-password-file old.pass --password-file new.pass
pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1 source.rar result.zip --input-password-file old.pass --no-encryption
```

## Зависимости и конфигурация

Можно скопировать каталог `ArcTree-PS` целиком. Требуются `pwsh` 7.6,
разрешённый `Add-Type` для сборки и запуска из исходников и архиваторы в `PATH`
либо в доверенном рабочем каталоге. Из Windows PowerShell 5.1 можно запустить
`ArcTree.ps1` напрямую. Он передаст аргументы установленному `pwsh.exe`.

Для записи RAR нужен `Rar.exe`, для 7z и чтения RAR при перепаковке — `7z.exe`.
ZIP читает и пишет `PkZipC.exe`, для шифрования имён нужен SecureZIP.
Python, отдельный SDK и установка модулей
для запуска не нужны.

Только для `backup -a tar.zst` нужна нативная библиотека Zstandard.
В Windows используется `libzstd.dll` из `PATH` или из
`%ProgramFiles%\Git\mingw64\bin` при наличии Git for Windows. Разрядность
DLL должна совпадать с `pwsh`. Запись потоковая, без промежуточного TAR.
Для старых Python-архивов см. [переход на общий отпечаток](../README.md#tar--zstandard).

По умолчанию в рабочей копии используется [корневой ArcTree.json](../ArcTree.json),
при отдельном размещении — `ArcTree.json` рядом с `ArcTree.ps1`.
Для собственного профиля укажите `--config FILE`. При отсутствии выбранного
файла действуют [стандартные профили](modules/defaults.json).
Ошибки существующего JSON останавливают запуск.

### Необязательная сборка DLL

Для частого запуска из нового процесса один раз выполните из корня репозитория

```powershell
pwsh -NoProfile -File .\ArcTree-PS\Build.ps1
```

При отдельном размещении запустите `pwsh -NoProfile -File .\Build.ps1` из
папки скриптов. Сборка создаёт `bin/` рядом со скриптами. Обычные команды
остаются прежними. После изменения C# повторите сборку в новом процессе.

Переносите папку вместе с `modules/*.cs`. Папка `bin/` необязательна.
Если DLL отсутствует, повреждена или не соответствует исходнику либо среде,
загрузчик компилирует этот помощник в памяти. Запуск ничего не пишет в `bin/`.
Используйте только доверенную копию всей папки, включая DLL и файлы проверки.

Чтобы принудительно проверить исходники, задайте `$env:ARCTREE_PS_SOURCE = '1'`
перед запуском нового `pwsh`. Для возврата к автоматическому выбору выполните
`Remove-Item Env:ARCTREE_PS_SOURCE`. Уже загруженные типы живут до выхода из процесса.
Выбор режима не меняет состояние резервной копии. См. [ADR 016](../docs/adr/016-optional-powershell-build.md).

## Совместимость ArcRePack и повторный запуск

Синтаксис параметров, таблица паролей, тома и ограничения переноса описаны
в [общем руководстве ArcRePack](../docs/arcrepack.md). В его примерах замените
`arcrepack` на `pwsh -NoProfile -File .\ArcTree-PS\ArcRePack.ps1`.

- Передавайте номинальное имя результата. Для стандартного профиля 7z первый
  том имеет суффикс `.7z.001`.
- Зашифрованный вход требует `--input-password-file` или `--input-password`.
  Параметры `--input-password` и `--password` без значений запрашивают
  скрытый ввод. Явный текст виден в аргументах процесса. Без нового пароля
  защита сохраняется. Снять её можно только явно через `--no-encryption`.
- Исходные тома остаются на месте. Для замены всего старого комплекта добавьте
  `--overwrite`. Результат публикуется после проверки архиватором, сравнения
  путей, размеров, шифрования и SHA-256 содержимого. В Windows атрибут
  «только чтение» на любом прежнем томе результата блокирует замену всего
  комплекта до перемещения первого тома.
- Публикация требует поддержки жёстких ссылок. Замена нескольких томов
  не атомарна. При ошибке отката сохраните указанный каталог `rollback`.
  После аварийного завершения [проверьте тома и блокировку](../docs/arcrepack.md#тома-и-безопасный-повторный-запуск).
- Код `0` означает успех, `2` — ошибку синтаксиса, `101` — отказ при проверке
  параметров или содержимого, `104` — отсутствие архиватора, `105` — ошибку
  ввода-вывода или блокировку, `106` — сбой проверки результата или отката,
  `107` — превышение длины команды, `130` — прерывание.

## Проверки

```powershell
pwsh -NoProfile -File .\ArcTree-PS\tests\Run-Tests.ps1
python -B .\ArcTree-PS\tests\test_backup.py -v
python -B .\ArcTree-PS\tests\test_compatibility.py -v
```

Первая команда проверяет модули без сторонних пакетов и архиваторов.
Остальные выполняются в репозитории с Python 3.12.10+ или 3.13+.
`test_backup.py` чередует обе реализации, проверяет метаданные, содержимое,
отказы и восстановление. Для теста TAR нужны также Python-пакет `zstandard`
и нативная библиотека. На Windows с тремя архиваторами `test_compatibility.py`
запускает PowerShell из временного каталога и проверяет результаты
через [оригинальные тесты](../tests/test_arcrepack.py), в том числе все девять
пар форматов с томами по 64 КиБ. При отсутствии программ эти сценарии пропускаются.

Основные точки входа — [ArcTree.ps1](ArcTree.ps1) и [ArcRePack.ps1](ArcRePack.ps1).
[ArchiveBackup](modules/ArchiveBackup.psm1) управляет запуском,
[BackupState](modules/BackupState.ps1) — состоянием и блокировкой,
[BackupJobs](modules/BackupJobs.ps1) — отпечатками и выбором действия.
[BackupPlan](modules/BackupPlan.ps1) строит снимки при каждом проходе.
[BackupCodec](modules/BackupCodec.cs) сравнивает их и кодирует состояние для обмена с Python.
За профили и процессы отвечает
[ArchiveCommon](modules/ArchiveCommon.psm1), за разбор списков и проверку байтов —
[ArchiveManifest](modules/ArchiveManifest.ps1), за порядок действий и откат —
[ArchiveRePack](modules/ArchiveRePack.psm1). Границы реализаций описаны
в [ADR 014](../docs/adr/014-powershell-port.md).
