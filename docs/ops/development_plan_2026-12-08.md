# BlueSky-bot — план разработки и статус (2026-12-08)

**Прод:** `192.168.2.6` (Tanix TX9 Pro / Armbian), unit `bluesky-bot`, cwd `/opt/bluesky-bot`
**Репозиторий:** `G:\cursor\BlueSky-bot` (ветка `main`)
**Исходный план:** `C:\Users\gorel\.opencode\plan\bluesky-bot-update-improvement-2026-12-04.md` (устарел, этот документ его заменяет)
**Цель:** замкнутый контур обучения, работающие изображения, качественный контент, измеримый рост.

---

## 1. Текущее состояние (проверено 08.12.2026)

- Сервис `active`, **NRestarts=0** (ручной рестарт 08.12 для деплоя W4 не считается), память ~171 МБ при лимите 512 МБ.
- Health-check на проде: **Overall OK**, exit 0 (heartbeat свежий, image fail 0%, retro 4.2 дня, guard drop 0.3%, диск 28.7% свободно).
- `pytest -q`: **692 passed, 3 skipped**.
- Подписчики: 2745 (на 04.12), 2753 (живой замер 08.12), +31/7д ≈ 4.4/день.
- Guard: `mean_reward=0.1451`, `credit_mass=271.15` (+5.2/день с 04.12), `top_arm_share=0.197`.
- Теги: `prod-2026-12-04`, `prod-2026-12-04-w1w2`, `prod-2026-12-04-w3`, `prod-2026-12-08-w4`, `prod-2026-12-08-w5`, `prod-2026-12-08-w5.1`.
- ⚠️ **Runtime-дрейф (08.12):** 66 из 75 файлов на проде отличаются от `opt`-зеркала репозитория; прод не совпадает и с тегом `prod-2026-12-04`. Полный runtime-релиз не сделан; W4-связка бота (`fecd32d`) задеплоится только с ним.

---

## 2. Что уже сделано

| Этап | Статус | Коммиты / итог |
|---|---|---|
| W0. Заморозка и коммит прода | ✅ | `c73c1f3`, `f8d8c88`, тег `prod-2026-12-04` |
| W1. Контур обучения | ✅ | periodic retro из `BotCycleRunner.tick`, guard 1/сутки, expiry `proposed`-гипотез, `retro_health` в weekly report |
| W2. Изображения | ✅ | `google/gemini-2.5-flash-image`, проверено 10/10 на хосте, `image_fail_rate` в статистике |
| W3.1. Качество контента | ✅ | source_url из link-card считается источником, TRUTHFULNESS RULES в промптах, счётчики отказов |
| W4. Аналитика когорты | ✅ задеплоено 08.12 | `a8c3898`, `15d17f9`: `coverage_gap_reason`, порог 0.98, retention только на зрелой когорте, follow-back по источнику/теме, 11 тестов. Деплой: `follower_analytics.py` (sha256 `568ecfd0…`), бэкап `backups/2026-12-08-pre-w4/`, рестарт, health-check OK. Связка `profile_count`/`coverage_gap_reason` в боте: `fecd32d` (ждёт runtime-релиза) |
| W3.2. Контентный эксперимент | ✅ запущен 08.12 | `8a62103`: `docs/ops/content_experiment.md`, `scripts/content_experiment_report.py`, 10 тестов. Baseline на проде: 573 поста, отчёты `content_experiment_2026-12-08.json/.md` |
| W5.1. Конфиги | ✅ задеплоено | `/etc/bot_config.json` удалён как ложный SoT (бэкап на хосте), `build-deb.sh`/`conffiles` поправлены, `docs/ops/configuration.md` |
| W5.3. Мониторинг | ✅ задеплоено | `scripts/prod_health_check.sh` + `app/health_report.py` (9 проверок), `docs/ops/monitoring.md`, пороги heartbeat 120/240 мин, локальное/UTC время разбирается корректно |

**Что писалось сабагентами и потребовало исправлений:** B отчитался о несуществующем коммите, D первая попытка пустая, C и B-fix не добавили тесты/ошиблись с timezone. Все отчёты проверялись независимо.

---

## 3. Мультиагентный протокол

1. **Один файл — один владелец.** Пакеты не пересекаются по файлам.
2. **Изоляция:** каждый агент работает в отдельном git worktree (`opencode.worktree_create`), своя ветка `ws/<пакет>`.
3. **Прод трогает только Release-агент (или главная сессия).** Остальные агенты не используют ssh/scp.
4. **Конфиги** (`bot_config.json`, `.env`) меняет только Ops-поток.
5. **Перед merge:** полный `pytest -q` + `git status` чистый. После изменения `app/` — `bash packaging/sync-opt-from-sot.sh`.
6. **Одно изменение за релиз:** нельзя одновременно менять follow-лимиты, частоту постов и форматы контента.
7. **Лимиты прода:** не более 5 постов/день, retro не чаще 1 раза в UTC-сутки.
8. **Проверка отчётов агента обязательна:** diff, тесты, реальный запуск. Отчёты агентов не считать доказательством.

**Роли:** `ops-agent` (конфиги, packaging, docs/ops), `monitoring-agent` (health-check), `analytics-agent` (follower/follow), `content-agent` (форматы, отчёты), `release-agent` (merge, деплой, теги, манифесты).

---

## 4. Оставшиеся задачи

### P0 (сделать в ближайший релиз)
1. ~~**Деплой W4**~~ ✅ 08.12: `follower_analytics.py` скопирован на прод, рестарт, health-check OK (heartbeat свежий, NRestarts=0, Traceback нет). Манифест: `reports/deploy_manifest_2026-12-08-w4.json`.
2. ~~**Запустить отчёт W3.2 на проде**~~ ✅ 08.12: `content_experiment_report.py` задеплоен в `/opt/bluesky-bot/scripts/`, baseline — 573 поста (24h: format_a 47 / format_b 50; 7d format_b = 13 постов, статистически незрелый).
3. **Runtime-релиз (66 файлов):** подготовить полный деплой `opt`-зеркала (бэкап `/opt/bluesky-bot`, остановка, синк, smoke, рестарт, health-check, план отката) и включить в него связку W4 (`fecd32d`). Одиночный деплой `bluesky_bot_v2.py` запрещён из-за дрейфа.

### P1 (наблюдение, 14 дней)
3. **W3.2 эксперимент форматов** по `docs/ops/content_experiment.md`: format_a = практический разбор/чеклист, format_b = аргументированное мнение с вопросом. Метрики 24h/7d: replies/post, reposts/post, доля постов с обсуждением. Цели: ≥0.25, ≥0.08, ≥25%.
4. **W4 follow-эксперимент:** сравнить `suggestions` vs `timeline` по follow-back 48h/7d, темы culture/climate/tech/ai; не увеличивать объём follow. Цели: 48h ≥10%, 7d ≥6%.
5. **Мониторинг:** ✅ cron `*/15` установлен 08.12: `prod_health_check.sh` + сэмплирование памяти/диска в `reports/memory_profile.log` (проверено — записи идут). ⚠️ Webhook алертов не настроен (`HEALTH_WEBHOOK_URL` пуст, в конфиге/коде канала уведомлений нет), поэтому срабатывание уведомлений проверить нельзя, пока не задан получатель. Плюс ежедневный cron 06:00: отчёт W3.2 + follow-quality в `reports/daily_analytics.log` (проверено вручную).

### P2 (по данным наблюдения)
6. **Cohort coverage:** ⚠️ диагностировано 08.12 — gap структурный (~24%), не pagination. Живой замер: `followersCount=2753`, `getFollowers`=2090 уникальных за 27 страниц (курсор исчерпан, дублей 0, gap 663). Все 26 снапшотов с 25.11 `complete=True`, размер стабильно 2060→2090; бот никого не блокирует (ledger: только like/follow/repost). Вероятно, AppView скрывает из `getFollowers` заблокировавших/удалённых/деактивированных, но `followersCount` их считает. Вывод: цель ≥98% через `getFollowers`, скорее всего, недостижима, и retention-gate 0.98 навсегда закроется — нужно решение по порогу или источнику ожидаемого числа. Дополнительно: связка исправлена в `fecd32d` (`classify_coverage_gap` + передача `profile_count`/`coverage_gap_reason` в `tracker.apply`, тесты 692 passed); деплой ждёт runtime-релиза, т.к. прод-версия бота от 04.12.
7. **Память:** 08.12 после рестарта 171 МБ при лимите 512 МБ, пик 175.8 МБ; в journal прошлого инстанса был пик 512 МБ. 7-дневный профиль собирается cron (каждые 15 мин). `MemoryMax` не менять до данных профиля.
8. **Диск:** 28.7% свободно (1.9 ГБ), `bot.log` ~9.5 МБ + ротация (`.1`/`.2` по 20 МБ) — роста нет.

---

## 5. Что НЕ делать

1. Не снимать `llm_retro.dry_run` до критериев из `ai_docs/develop/plans/2026-10-19-llm-retro-dry-run-criteria.md`.
2. Не включать `engagement_learning` без пересмотра калибровки наград.
3. Не включать `followers_reward_weight` до зрелой и покрытой когорты.
4. Не менять одновременно follow-лимиты, частоту постов и форматы.
5. Не увеличивать постинг выше 5/день.
6. Не оценивать обучение только по лайкам: основной сигнал — replies/reposts и удержание.

---

## 6. KPI

| Метрика | Сейчас | Цель |
|---|---:|---:|
| Followers/day (7d) | 4.4 | ≥5.0 |
| Follow-back 48h | 8.8% | ≥10% |
| Follow-back 7d | 4.7% | ≥6% |
| Replies/post 24h | 0.145 | ≥0.25 |
| Reposts/post 24h | 0.039 | ≥0.08 |
| Посты с обсуждением 24h | ~13% | ≥25% |
| Mean reward | 0.145 | ≥0.16 |
| Credit/day | ~5.2 | ≥5 |
| Top arm share | 0.197 | <0.5 |
| Image failure rate | 0% | <10% |
| Cohort coverage | 75.96% | ≥98% |
| Tracebacks / рестарты (7d) | 0 / 0 | 0 / 0 |

---

## 7. Артефакты

- Манифесты деплоя: `reports/deploy_manifest_2026-12-04.json`, `reports/deploy_manifest_2026-12-08.json`, `reports/deploy_manifest_2026-12-08-w4.json` (gitignored).
- Health-report на проде: `/opt/bluesky-bot/reports/health_YYYY-MM-DD.json`; логи cron: `reports/health_cron.log`, `reports/memory_profile.log`, `reports/daily_analytics.log`.
- Отчёт эксперимента: `/opt/bluesky-bot/reports/content_experiment_YYYY-MM-DD.json/.md`.
- Бэкапы прод-состояния: `/opt/bluesky-bot/backups/2026-12-04-pre-w1/`, `/opt/bluesky-bot/backups/2026-12-08-pre-w5/`.
