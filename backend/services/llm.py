import json
import logging
import time
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from config import OPENROUTER_API_KEY, DEFAULT_MODEL, OPENROUTER_LOG_DIR

logger = logging.getLogger(__name__)

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

# --- Russian scientific report synthesis prompts ---

SYSTEM_PROFILE = """Ты старший научный аналитик НИИ РАН. Пиши на русском языке связный научно-аналитический текст.
Сохраняй доказательность: факты подкрепляй source IDs из предоставленного реестра источников. Не выдумывай новые source IDs.
Сохраняй все URL, DOI, номера патентов и НПА из исходных материалов, но не печатай библиографию вручную, если не попросят отдельно.
Показывай причинно-следственные связи, механизмы, ограничения данных и противоречия источников.
Тон: научный, точный, читаемый, пригодный для экспертного рецензирования.
Химические формулы записывай с HTML-тегами подстрочного/надстрочного текста: H<sub>2</sub>O, Ca<sup>2+</sup>, NO<sub>3</sub><sup>−</sup>, Fe<sub>2</sub>O<sub>3</sub>."""

DRAFT_PROMPT = """Ты пишешь полный научно-аналитический отчет уровня НИИ РАН на 50-60 страниц A4.

Тема отчета: {{THEME}}

Структура отчета (outline):
{{OUTLINE}}

ОБЯЗАТЕЛЬНАЯ СТРУКТУРА ОТЧЕТА (все разделы обязательны):
1. Аннотация (400-600 слов) — ключевые выводы, масштаб, практическое значение
2. Введение (800-1200 слов) — контекст, актуальность, исследовательские вопросы
3. Методология и протокол доказательств (600-900 слов)
4. Научно-технологический базис (2000+ слов) — биомеханизмы, классы подходов, доклинические/клинические данные, таблица классов препаратов
5. Патентный ландшафт (2000+ слов) — патентные семейства РФ/ЕАПО vs мировые, динамика, правообладатели, таблица
6. FTO, сроки действия и правовые риски для РФ (1800+ слов) — блокирующие патенты, исключения Болар, таблица FTO-рисков
7. Регуляторный контур РФ/ЕАЭС (1500+ слов) — регистрация, КИ, GMP, фармаконадзор, таблица маршрутов
8. Рыночная и фармакоэкономическая аналитика (2000+ слов) — TAM/SAM/SOM, госзакупки, ЖНВЛП, таблица сегментов
9. Ландшафт компаний, разработок, коопераций и сделок (1500+ слов)
10. Сценарный анализ на 12-24 месяца (1000+ слов) — минимум 3 сценария
11. Карта рисков и меры снижения (1000+ слов) — таблица рисков
12. Итоговые выводы для научно-технологической стратегии (800+ слов)
14. Библиография — НЕ ПИШИ вручную; она будет собрана автоматически после генерации отчета

СТРОГИЕ ПРАВИЛА ФОРМАТА:
- Выдай текст отчета в формате Markdown. Начни сразу с ## 1. Аннотация.
- Пиши ТОЛЬКО на русском языке (кроме URL, DOI, названий документов, международных аббревиатур).
- Связный научный текст с логическими переходами. Буллеты — только где улучшают читаемость.
- Сохраняй ВСЕ конкретные URL, DOI, номера патентов и НПА из исходных материалов через корректные source IDs.
- Ссылки в тексте оформляй ТОЛЬКО как inline citations вида [SRC-001] или [SRC-001, SRC-014].
- Не выдумывай новые source IDs. Используй только те source IDs, которые есть в реестре источников.
- Не печатай вручную финальную библиографию и не добавляй раздел 14 в конце: он будет собран автоматически.
- Не включай в основной отчет разделы с критикой, пробелами данных, следующими исследовательскими вопросами или source appendix: они сохраняются отдельно как дополнительные материалы.
- Не выдумывай факты, числа, статусы патентов, нормы права.
- Добавляй содержательные markdown-таблицы где уместно.
- Химические формулы оформляй HTML-тегами: H<sub>2</sub>O, CO<sub>2</sub>, Ca<sup>2+</sup>.
- Минимальный общий объем: 18000 слов. Пиши развернуто и аналитически.

После полного текста отчета, добавь блок критики:

===КРИТИКА===
Проведи самоанализ написанного отчета:
- Какие разделы раскрыты недостаточно глубоко?
- Какие данные из исходных материалов не были использованы?
- Где есть логические пробелы или слабые переходы?
- Какие таблицы или сравнения стоило бы добавить?
- Соответствует ли объем каждого раздела требованиям?
- Есть ли противоречия между разделами?
Будь конкретен и самокритичен.

{{COMMENTS}}"""

REVISE_PROMPT = """Ты ревизор научно-аналитического отчета уровня НИИ РАН.

Тема отчета: {{THEME}}

Ниже — черновик отчета и критика к нему. Твоя задача — выпустить ИСПРАВЛЕННУЮ ФИНАЛЬНУЮ ВЕРСИЮ отчета.

КРИТИКА (что нужно исправить):
{{CRITIQUE}}

ПРАВИЛА РЕВИЗИИ:
- Выдай ПОЛНЫЙ текст отчета заново (не diff, не фрагменты — весь отчет целиком).
- Исправь все проблемы, указанные в критике.
- Расширь слабые разделы, добавь недостающие данные из исходных материалов.
- Не сокращай то, что уже хорошо написано.
- Сохрани формат Markdown, inline citations вида [SRC-001], таблицы.
- Не выдумывай новые source IDs. Используй только source IDs из реестра источников.
- Не добавляй вручную раздел библиографии: он будет собран автоматически после ревизии.
- Не включай в основной отчет разделы с критикой, пробелами данных, следующими исследовательскими вопросами или source appendix: они сохраняются отдельно.
- Химические формулы: H<sub>2</sub>O, Ca<sup>2+</sup>.
- Минимальный объем: 18000 слов.
- Начни сразу с ## 1. Аннотация.

{{COMMENTS}}"""


_model_limits: dict[str, int] = {}  # model_id -> max_completion_tokens


def _redact_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted = {}
    for key, value in headers.items():
        if key.lower() == "authorization":
            redacted[key] = "Bearer ***"
        else:
            redacted[key] = value
    return redacted


def _write_openrouter_log(payload: dict):
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    request_id = payload.get("request_id", "unknown")
    path = OPENROUTER_LOG_DIR / f"{ts}_{request_id}.json"
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        logger.exception("Failed to write OpenRouter request log")


async def _openrouter_request(
    method: str,
    endpoint: str,
    *,
    json_payload: dict | None = None,
    timeout: float = 120.0,
) -> httpx.Response:
    request_id = uuid4().hex
    request_started_at = datetime.now(timezone.utc).isoformat()
    started = time.perf_counter()

    url = f"{OPENROUTER_BASE}{endpoint}"
    headers = {"Authorization": f"Bearer {OPENROUTER_API_KEY}"}
    if json_payload is not None:
        headers["Content-Type"] = "application/json"

    response = None
    error = None

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(method, url, headers=headers, json=json_payload)
            return response
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        payload = {
            "request_id": request_id,
            "request_started_at": request_started_at,
            "response_received_at": datetime.now(timezone.utc).isoformat(),
            "elapsed_ms": elapsed_ms,
            "method": method,
            "endpoint": endpoint,
            "url": url,
            "request": {
                "headers": _redact_headers(headers),
                "json": json_payload,
            },
            "response": None,
            "error": error,
        }

        if response is not None:
            try:
                response_body = response.json()
            except Exception:
                response_body = response.text
            payload["response"] = {
                "status_code": response.status_code,
                "headers": dict(response.headers),
                "body": response_body,
            }

        _write_openrouter_log(payload)


async def _fetch_model_limits() -> dict[str, int]:
    """Fetch and cache max_completion_tokens for all models."""
    if _model_limits:
        return _model_limits
    try:
        resp = await _openrouter_request("GET", "/models")
        resp.raise_for_status()
        for m in resp.json()["data"]:
            limit = (m.get("top_provider") or {}).get("max_completion_tokens")
            if limit:
                _model_limits[m["id"]] = int(limit)
    except Exception as e:
        logger.warning("Failed to fetch model limits: %s", e)
    return _model_limits


async def list_models() -> list[dict]:
    resp = await _openrouter_request("GET", "/models")
    resp.raise_for_status()
    data = resp.json()["data"]
    # Update limits cache while we have the data
    for m in data:
        limit = (m.get("top_provider") or {}).get("max_completion_tokens")
        if limit:
            _model_limits[m["id"]] = int(limit)
    return [
        {
            "id": m["id"],
            "name": m.get("name", m["id"]),
            "pricing": m.get("pricing", {}),
            "max_completion_tokens": (m.get("top_provider") or {}).get("max_completion_tokens"),
        }
        for m in sorted(data, key=lambda x: x.get("name", x["id"]))
    ]


async def chat_completion(
    messages: list[dict],
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
) -> str:
    model = model or DEFAULT_MODEL
    # Check max_tokens against model's actual limit
    limits = await _fetch_model_limits()
    model_max = limits.get(model)
    if model_max and max_tokens > model_max:
        raise ValueError(
            f"Модель {model} поддерживает максимум {model_max} выходных токенов, "
            f"а для синтеза требуется {max_tokens}. "
            f"Выберите модель с большим лимитом (например, google/gemini-2.5-flash или google/gemini-2.5-flash-lite)."
        )
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    resp = await _openrouter_request(
        "POST",
        "/chat/completions",
        json_payload=payload,
        timeout=600.0,
    )
    if not resp.is_success:
        body = resp.text
        logger.error("OpenRouter %s for model=%s max_tokens=%s: %s", resp.status_code, model, max_tokens, body)
        raise httpx.HTTPStatusError(
            f"OpenRouter {resp.status_code}: {body[:500]}",
            request=resp.request,
            response=resp,
        )
    return resp.json()["choices"][0]["message"]["content"]


def _parse_json_response(raw: str):
    """Parse JSON from LLM response, handling markdown code fences."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        raw = raw.rsplit("```", 1)[0]
    return json.loads(raw)


def _clean_output(text: str) -> str:
    """Remove LLM artifacts: code fences, English preambles."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()
    # Remove English preamble lines before first markdown heading
    lines = text.split("\n")
    start = 0
    for i, line in enumerate(lines):
        if line.strip().startswith("#"):
            start = i
            break
    if start > 0:
        text = "\n".join(lines[start:])
    return text.strip()


async def generate_outline(theme: str, model: str | None = None) -> str:
    messages = [
        {
            "role": "system",
            "content": (
                "Ты архитектор научных отчетов. Сгенерируй детальный план для научно-аналитического "
                "отчета объемом 50-60 страниц A4. Отчет посвящен патентному ландшафту и рыночному анализу "
                "в области медицинских/биомедицинских технологий с акцентом на Россию и ЕАЭС.\n\n"
                "Обязательная структура:\n"
                "1) Аннотация (1-2 стр.)\n"
                "2) Введение: научный и прикладной контекст, исследовательские вопросы\n"
                "3) Методология и протокол доказательств\n"
                "4) Научно-технологический базис (биомеханизмы, классы подходов, состояние исследований)\n"
                "5) Патентный ландшафт (по патентным семействам, РФ/ЕАПО в сравнении с мировым, динамика, правообладатели)\n"
                "6) Свобода действий (FTO), сроки действия и правовые риски для РФ\n"
                "7) Регуляторный контур РФ/ЕАЭС (регистрация, надлежащие практики, фармаконадзор, доступ к рынку)\n"
                "8) Рыночная и фармакоэкономическая аналитика (общий/доступный/целевой рынок, каналы, ценовые рамки)\n"
                "9) Ландшафт компаний, разработок, коопераций и сделок\n"
                "10) Сценарный анализ на 12-24 месяца (минимум 3 сценария)\n"
                "11) Карта рисков и меры снижения\n"
                "12) Итоговые выводы для научно-технологической стратегии\n"
                "14) Библиография\n\n"
                "Для каждого раздела добавь 3-6 подпунктов. Пиши на русском. Формат: Markdown с иерархическими заголовками."
            ),
        },
        {
            "role": "user",
            "content": f"Сгенерируй детальный план отчета по следующей медицинской/научной теме:\n\n{theme}",
        },
    ]
    return await chat_completion(messages, model=model, max_tokens=4096)


async def generate_questions(
    outline: str,
    theme: str,
    model: str | None = None,
    count: int = 6,
) -> list[str]:
    messages = [
        {
            "role": "system",
            "content": (
                f"Ты стратег научных исследований. На основе плана отчета и темы сгенерируй ровно {count} глубоких "
                "исследовательских вопросов на русском языке. Каждый вопрос должен быть достаточно развернутым "
                "для проведения сессии глубокого исследования (через ChatGPT, Claude или Gemini).\n\n"
                "Требования к вопросам:\n"
                f"- Верни ровно {count} вопросов, без пропусков и объединения нескольких вопросов в один пункт.\n"
                "- Вопросы должны покрывать разные разделы плана и в совокупности обеспечивать полноту отчета на 50-60 стр.\n"
                "- Акцент на российскую/ЕАЭС специфику: патенты РФ/ЕАПО, регуляторика ГРЛС/Минздрав, "
                "рынок РФ, госзакупки 44-ФЗ/223-ФЗ, ЖНВЛП, локализация производства.\n"
                "- Включай вопросы по: патентному ландшафту (покрытие РФ/ЕАПО), анализу свободы действий (FTO), "
                "регуляторному пути в РФ/ЕАЭС, рыночной аналитике РФ, ландшафту компаний в РФ, "
                "НИОКР и клиническому пайплайну в РФ, стратегической дорожной карте.\n"
                "- Каждый вопрос должен содержать конкретные указания, что именно исследовать.\n\n"
                "Верни ТОЛЬКО JSON-массив строк, без другого текста."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Тема: {theme}\n\n"
                f"План отчета:\n{outline}\n\n"
                f"Сгенерируй ровно {count} исследовательских вопросов как JSON-массив."
            ),
        },
    ]
    raw = await chat_completion(messages, model=model, max_tokens=2048, temperature=0.5)
    return _parse_json_response(raw)


async def generate_refinement_questions(
    outline: str, report: str, score_details: dict, theme: str, model: str | None = None
) -> list[str]:
    messages = [
        {
            "role": "system",
            "content": (
                "Ты стратег научных исследований, рецензирующий незавершенный научно-аналитический отчет. "
                "На основе текущего состояния отчета, оценки полноты и выявленных пробелов "
                "сгенерируй 3-6 дополнительных исследовательских вопросов на русском языке для заполнения пробелов. "
                "Акцент на российскую/ЕАЭС специфику. "
                "Верни ТОЛЬКО JSON-массив строк."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Тема: {theme}\n\n"
                f"План отчета:\n{outline}\n\n"
                f"Текущий отчет (первые 5000 символов):\n{report[:5000]}\n\n"
                f"Оценка полноты: {score_details}\n\n"
                "Сгенерируй дополнительные исследовательские вопросы для заполнения пробелов."
            ),
        },
    ]
    raw = await chat_completion(messages, model=model, max_tokens=2048, temperature=0.5)
    return _parse_json_response(raw)


async def generate_draft(
    theme: str,
    outline: str,
    research_materials: str,
    model: str | None = None,
    comments: str = "",
) -> tuple[str, str]:
    """Generate full report draft + self-critique in a single LLM call.

    Returns (report_content, critique_text).
    """
    comments_section = ""
    if comments:
        comments_section = f"Дополнительные указания от пользователя:\n{comments}"

    prompt = DRAFT_PROMPT.replace("{{THEME}}", theme)
    prompt = prompt.replace("{{OUTLINE}}", outline)
    prompt = prompt.replace("{{COMMENTS}}", comments_section)

    user_msg = (
        f"{prompt}\n\n"
        f"Deep-research материалы и реестр источников:\n{research_materials}"
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROFILE},
        {"role": "user", "content": user_msg},
    ]

    raw = await chat_completion(messages, model=model, max_tokens=65000, temperature=0.3)
    raw = _clean_output(raw)

    # Split report from critique
    delimiter = "===КРИТИКА==="
    if delimiter in raw:
        parts = raw.split(delimiter, 1)
        report_content = parts[0].strip()
        critique_text = parts[1].strip()
    else:
        # Fallback: no critique delimiter found
        report_content = raw
        critique_text = "Критика не была сгенерирована. Пожалуйста, добавьте свои замечания вручную."

    return report_content, critique_text


async def revise_draft(
    theme: str,
    draft: str,
    critique: str,
    research_materials: str,
    model: str | None = None,
    comments: str = "",
) -> str:
    """Revise a report draft based on critique. Returns the revised report."""
    comments_section = ""
    if comments:
        comments_section = f"Дополнительные указания от пользователя:\n{comments}"

    prompt = REVISE_PROMPT.replace("{{THEME}}", theme)
    prompt = prompt.replace("{{CRITIQUE}}", critique)
    prompt = prompt.replace("{{COMMENTS}}", comments_section)

    user_msg = (
        f"{prompt}\n\n"
        f"ЧЕРНОВИК ОТЧЕТА:\n{draft}\n\n"
        f"Deep-research материалы и реестр источников:\n{research_materials}"
    )

    messages = [
        {"role": "system", "content": SYSTEM_PROFILE},
        {"role": "user", "content": user_msg},
    ]

    raw = await chat_completion(messages, model=model, max_tokens=65000, temperature=0.3)
    raw = _clean_output(raw)

    # Remove any critique section if the LLM added one
    delimiter = "===КРИТИКА==="
    if delimiter in raw:
        raw = raw.split(delimiter, 1)[0].strip()

    return raw


async def score_report(outline: str, report: str, model: str | None = None) -> dict:
    """Score report section-by-section, then aggregate."""
    import re as _re

    # Split report into sections by ## headings
    section_splits = _re.split(r"(?=^## )", report, flags=_re.MULTILINE)
    section_splits = [s.strip() for s in section_splits if s.strip()]

    section_scores = []
    for section_text in section_splits:
        first_line = section_text.split("\n", 1)[0].strip().lstrip("#").strip()
        word_count = len(section_text.split())

        messages = [
            {
                "role": "system",
                "content": (
                    "Ты эксперт по оценке качества научных отчетов. Оцени ОДИН раздел отчета.\n"
                    "Выстави баллы от 0 до 100 по: depth (глубина анализа), sources (качество источников), "
                    "coherence (связность и читаемость).\n"
                    "Укажи конкретные пробелы.\n"
                    "Верни ТОЛЬКО JSON: {\"depth\": int, \"sources\": int, \"coherence\": int, \"gaps\": [str]}"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"План отчета:\n{outline}\n\n"
                    f"Раздел «{first_line}» ({word_count} слов):\n{section_text[:8000]}"
                ),
            },
        ]
        raw = await chat_completion(messages, model=model, max_tokens=1024, temperature=0.2)
        try:
            score = _parse_json_response(raw)
            score["section_title"] = first_line
            score["word_count"] = word_count
            section_scores.append(score)
        except Exception:
            section_scores.append({
                "section_title": first_line,
                "depth": 0, "sources": 0, "coherence": 0,
                "gaps": ["Не удалось оценить раздел"],
                "word_count": word_count,
            })

    # Aggregate
    total_words = sum(s["word_count"] for s in section_scores)
    n = max(len(section_scores), 1)
    avg_depth = round(sum(s.get("depth", 0) for s in section_scores) / n)
    avg_sources = round(sum(s.get("sources", 0) for s in section_scores) / n)
    avg_coherence = round(sum(s.get("coherence", 0) for s in section_scores) / n)

    expected_sections = 14
    coverage = min(100, round(len(section_splits) / expected_sections * 100))
    volume = min(100, round(total_words / 18000 * 100))

    dimensions = {
        "coverage": coverage,
        "depth": avg_depth,
        "sources": avg_sources,
        "coherence": avg_coherence,
        "volume": volume,
    }
    overall = round(sum(dimensions.values()) / len(dimensions))

    all_gaps = []
    for s in section_scores:
        for g in s.get("gaps", []):
            all_gaps.append(f"[{s['section_title']}] {g}")

    return {
        "overall_score": overall,
        "dimensions": dimensions,
        "gaps": all_gaps,
        "section_scores": section_scores,
        "estimated_pages": round(total_words / 400),
        "word_count": total_words,
    }
