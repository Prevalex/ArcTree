# Публикация на PyPI

Один дистрибутив `arctree` устанавливает `arctree`, `arcrepack` и
`arctree-rename-slash`. Версия вычисляется `setuptools-scm` из Git-тега:
`v0.1.0` → `0.1.0`, `v0.2.0rc1` → `0.2.0rc1`. В `pyproject.toml`
нет статического номера; extra `tar-zst` остаётся необязательным.
Лицензия — MIT, текст входит в wheel и sdist.

## Однократная настройка

1. Для общедоступной установки из GitHub и ссылок в описании PyPI откройте
   репозиторий `Prevalex/ArcTree`. Приватный репозиторий требует доступа;
   сама публикация пакета на PyPI делает его дистрибутивы публичными.
2. В GitHub → Settings → Environments настройте **`pypi`** и **`testpypi`**.
   В обоих ограничьте Deployment branches and tags тегами `v*`. При необходимости
   добавьте required reviewers для ручного подтверждения публикации в `pypi`.
3. В аккаунтах PyPI и TestPyPI с включённой 2FA зарегистрируйте pending Trusted
   Publishers: [PyPI](https://pypi.org/manage/account/publishing/) и
   [TestPyPI](https://test.pypi.org/manage/account/publishing/).

   | Поле | PyPI | TestPyPI |
   | --- | --- | --- |
   | Project name | `arctree` | `arctree` |
   | Owner | `Prevalex` | `Prevalex` |
   | Repository name | `ArcTree` | `ArcTree` |
   | Workflow name | `publish.yml` | `publish.yml` |
   | Environment name | `pypi` | `testpypi` |

   Указывается имя файла, без `.github/workflows/`. Для уже существующего
   проекта publisher добавляется через Manage → Publishing.
   Pending publisher создаст проект при первой успешной загрузке и не
   резервирует имя заранее. Если имя недоступно, измените `project.name`,
   команды установки, URL environment и регистрацию publisher согласованно;
   имена CLI и Python-пакета могут остаться прежними.

API-токены и secrets для обоих индексов не нужны: каждый job публикации получает
короткоживущий OIDC-токен. Настройка описана в
[руководстве PyPA](https://packaging.python.org/en/latest/guides/publishing-package-distribution-releases-using-github-actions-ci-cd-workflows/).

## Проверка до выпуска

[CI](../.github/workflows/ci.yml) запускается для push в `main`, pull request
и вручную через Actions → CI → Run workflow. Тесты идут в Windows и Linux
на Python 3.12, 3.13 и 3.14, включая настоящий `tar.zst`; editable-установка
проверяется на 3.12. Затем собираются sdist и wheel **из этого sdist**,
метаданные проверяются `twine check --strict`, а оба файла устанавливаются
через pipx в Windows и Linux. Тесты запускают все три CLI вне checkout,
проверяют встроенную конфигурацию, отказ без extra и backup с `tar-zst`.
Проверки с внешними архиваторами выполняются только при наличии программ.
В job сборки отдельно проверяются настоящий стабильный тег, prerelease и
отказ публикации dirty-сборки во временном Git-репозитории.

Локальная проверка сборки и pipx в PowerShell:

```powershell
python -m pip install build twine pipx
python -m build --outdir dist-check
python -m twine check --strict dist-check/*
$env:ARCTREE_TEST_BUILD = '1'
python -m unittest discover -s tests -p test_release.py -v
Remove-Item Env:ARCTREE_TEST_BUILD
$env:ARCTREE_DIST_DIR = (Resolve-Path dist-check).Path
$env:ARCTREE_TEST_DIST = '1'
python -m unittest discover -s tests -p test_distribution.py -v
Remove-Item Env:ARCTREE_TEST_DIST, Env:ARCTREE_DIST_DIR
```

Используйте пустой выходной каталог: тест требует ровно один wheel и один
sdist. `dist/` и `dist-check/` исключены из Git. pipx-тест использует временные
каталоги и не меняет пользовательскую установку или `PATH`.

## Выпуск

1. Отправьте изменения в `main` и дождитесь успешного CI. Номер версии в
   исходниках менять не нужно. Создайте тег на нужном коммите:

   ```text
   git tag -a v0.1.0 -m "ArcTree 0.1.0"
   git push origin v0.1.0
   ```

   Для prerelease используйте PEP 440, например `v0.2.0rc1`. Оба типа
   выпуска проходят весь путь до PyPI. Между тегами SCM вычисляет dev-версию
   для разработки; такой wheel можно проверить локально, но выпуск его отклонит.
2. Push тега запускает [Publish to PyPI and TestPyPI](../.github/workflows/publish.yml).
   CI получает полную историю и теги, строит sdist и wheel из sdist.
   [`check_release.py`](../scripts/check_release.py) требует точного совпадения
   версии обоих файлов с тегом и отклоняет dev/local-версии, в том числе
   сборку из изменённой рабочей копии.
3. Отдельный job через Trusted Publisher загружает проверенные файлы в
   TestPyPI. Следующий job устанавливает **эту точную версию** через pipx
   только из TestPyPI и запускает три CLI. Служебный pip для pipx заранее
   подготавливается командой `pipx upgrade-shared` из PyPI, поскольку TestPyPI
   не содержит актуального pip. У базового пакета нет зависимостей,
   поэтому смешивать индексы для этой проверки не нужно. Если индекс ещё не
   обновился, установка повторяется до пяти раз с паузами по десять секунд.
4. После успешной проверки другой job загружает **те же wheel и sdist** в
   PyPI без пересборки. Если настроены reviewers, подтвердите deployment.
   GitHub Release с описанием изменений можно создать на уже выпущенном теге;
   его публикация повторно ничего не загружает.
5. Проверьте [PyPI](https://pypi.org/project/arctree/) и установку:

   ```text
   pipx install arctree
   arctree -h
   arcrepack -h
   ```

Версия сохраняется в метаданных sdist, поэтому его можно собрать без `.git`.
Для сборки обычного checkout нужны Git и полная история с тегами; копия
Python-файлов без Git и без метаданных sdist не заменяет исходный дистрибутив.
Основания выбора описаны в [ADR 013](adr/013-tagged-package-releases.md).

## Повтор после сбоя

Оба индекса запрещают перезапись опубликованного файла версии. Если завершён
TestPyPI, а проверка установки или PyPI упали, используйте **Re-run failed jobs**:
уже успешную загрузку в TestPyPI повторять не нужно. Это также помогает при
задержке обновления тестового индекса. Условия доверия исправляются в настройках
publisher/environment без изменения уже собранных файлов.

После исправления кода или частичной загрузки, которую нельзя завершить повтором
упавшего job, выпускайте **новую версию и новый тег**. Не перемещайте публичный
тег и не включайте `skip-existing`, чтобы скрыть неполный выпуск. Повтор всех
jobs допустим, если ни один индекс ещё не принял файлы.

Если для продолжения требуется исправление workflow, не переносите выпущенный
тег. После проверки и отправки исправления в `main` используйте ручной режим:

```text
gh workflow run publish.yml --ref main -f release_tag=v0.1.0 -f source_run_id=ORIGINAL_RUN_ID
```

Он разрешён только из `main` и восстанавливает артефакты исходного запуска
без сборки и повторной загрузки в TestPyPI. Проверяются коммит исходного тега,
успех всех исходных CI jobs и загрузки TestPyPI, версии и SHA-256 обоих файлов
в TestPyPI. Затем повторяются установка через pipx и публикация в PyPI.
Если артефакты Actions уже удалены, этот режим отклонит запуск.

Администратор на время ручного запуска добавляет ветку `main` в Deployment
branches and tags environment `pypi`, а после окончания удаляет это правило.
Обычные выпуски по-прежнему разрешены только для тегов `v*`. Постоянный
API-токен и изменение Trusted Publisher для восстановления не требуются.
