"""What the wiki says to its owner about itself, in his language: the background runs' summaries, the journal's
entries, the names of dates and of clusters, the vault's ``index.md``.

These are sentences the host writes once and stores (a run's summary, a journal entry, a file in the vault), so they
are worded here, on the host, by the operator's language setting, and the app shows them as they come. They used to
be English internals in a Russian app, down to a raw statistics line. A count is never pasted next to a noun: a
template names its plural forms, ``{n:страница|страницы|страниц}``, and :func:`plural` picks one by the language's
rule.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from daedalus.host.notify_text import language

_FORMS = re.compile(r"\{(\w+):([^{}]+)\}")

TEXT: dict[str, dict[str, str]] = {
    "en": {
        "run.idle": "Nothing new to do",
        "run.failed": "Did not finish; it will try again later",
        "run.stopped": "Stopped before it finished",
        "run.no_model": "No model is chosen for background work",
        "wait.life cap": "the day's background budget is spent",
        "wait.host cap": "the day's budget is spent",
        "wait.no model": "no model is chosen",
        "wait.off": "background work is off",
        "wait.held": "compiling is paused",
        "hygiene": "Checked the wiki: {issues:new loose end|new loose ends}, {clusters:topic|topics}",
        "settle.done": "{merged:merge|merges}, {linked:pair|pairs} marked as probably one",
        "settle.capped": "{n:change|changes}; the rest waits: {why}",
        "settle.looked": "{n:page|pages} looked up",
        "settle.split": "{n:page|pages} split",
        "consolidate.done": "{n:import|imports} settled: {merged:merge|merges}, {linked:link|links}",
        "consolidate.capped": "{n:change|changes}; settling the import waits: {why}",
        "digest.done": "{n:import|imports} summed up",
        "vocabulary.done": "{n:new word|new words} reviewed, {folded} folded",
        "vocabulary.capped": "{n:new word|new words} wait: {why}",
        "episodes.done": "{n:day|days} written up",
        "episodes.capped": "{n:day|days} written up; the rest wait: {why}",
        "rollup.done": "{n:period|periods} rolled up",
        "rollup.capped": "{n:period|periods} rolled up; the rest wait: {why}",
        "maps.done": "Overview and filing rewritten after {n:changed page|changed pages}",
        "profile.done": "{added:line|lines} added to your profile from {n:memory record|memory records}",
        "profile.capped": "{n:changed memory record|changed memory records} wait: {why}",
        "nudges.done": "{shown:suggestion|suggestions} shown, {queued} queued",
        "brief.posted": "Brief for {day} posted",
        "brief.quiet": "Brief for {day} in Atlas; its notification after quiet hours",
        "brief.empty": "Brief for {day}: nothing needs you",
        "brief.prepared": "Brief for {day} prepared: {n:item|items}",
        "review.done": "Week to {day}: {pages:page|pages}, {episodes:day written up|days written up}, {threads:open thread|open threads}",
        "journal.merged": "Merged {pages} into «{into}»",
        "journal.marked_same": "Probably the same: {pages}",
        "journal.split": "Split «{title}» into {n:part|parts}",
        "journal.episode": "Wrote up {period}: «{title}»",
        "journal.episode.rewritten": "Wrote «{title}» again without what you removed",
        "journal.episode.emptied": "Put «{title}» in the archive: nothing was left in it after your removal",
        "archive.aftermath": "Written again by the night over messages you had removed",
        "journal.vocabulary": "The word «{word}» now means «{into}»",
        "journal.map": "Rewrote the overview and the filing page",
        "journal.profile": "{n:line|lines} added to your profile from your chats' memory",
        "journal.digest": "Import «{title}»: {messages:message|messages} into {episodes:day|days} and {pages:page|pages}",
        "journal.removed.archive": "Archived on your word: {pages:page|pages}, {raws:source|sources} set aside. {why}",
        "journal.removed.delete": "Deleted for good on your word: {pages:page|pages}, {raws:source|sources}",
        "journal.struck": "Struck «{what}» out of {pages:page|pages}",
        "journal.changed": "{what}: {pages:page|pages}",
        "cluster.private": "Private pages",
        "cluster.unnamed": "Miscellaneous",
        "cluster.summary": "{n:page|pages} around «{title}»",
        "cluster.private.summary": "{n:sensitive page|sensitive pages}",
        "index.title": "Atlas index",
        "index.totals": "{n:page|pages}, {clusters:topic|topics}",
        "index.empty": "No pages yet.",
        "index.unclustered": "Outside the topics",
        "index.aliases": "also known as",
        "sensitivity.private": "private",
        "sensitivity.sensitive": "sensitive",
        "months": "January,February,March,April,May,June,July,August,September,October,November,December",
        "months.of": "January,February,March,April,May,June,July,August,September,October,November,December",
        "date.day": "{day} {month} {year}",
        "date.week": "Week of {day} {month} {year}",
        "date.month": "{month} {year}",
        "date.quarter": "Quarter {q} of {year}",
    },
    "ru": {
        "run.idle": "Нового ничего",
        "run.failed": "Не получилось; попробую позже",
        "run.stopped": "Остановлено, не закончив",
        "run.no_model": "Для фоновой работы не выбрана модель",
        "wait.life cap": "фоновый бюджет на сутки исчерпан",
        "wait.host cap": "дневной бюджет исчерпан",
        "wait.no model": "не выбрана модель",
        "wait.off": "фоновая работа выключена",
        "wait.held": "разбор на паузе",
        "hygiene": "Проверил вики: {issues:новый хвост|новых хвоста|новых хвостов}, {clusters:тема|темы|тем}",
        "settle.done": "{merged:слияние|слияния|слияний}, {linked:пара отмечена|пары отмечены|пар отмечено} как вероятно одно",
        "settle.capped": "{n:изменение|изменения|изменений}; остальное ждёт: {why}",
        "settle.looked": "{n:страница найдена|страницы найдены|страниц найдено} по ссылкам",
        "settle.split": "{n:страница разделена|страницы разделены|страниц разделено}",
        "consolidate.done": "{n:импорт разобран|импорта разобраны|импортов разобрано}: {merged:слияние|слияния|слияний}, {linked:связь|связи|связей}",
        "consolidate.capped": "{n:изменение|изменения|изменений}; разбор импорта ждёт: {why}",
        "digest.done": "{n:итог импорта подведён|итога импортов подведены|итогов импортов подведено}",
        "vocabulary.done": "{n:новое слово разобрано|новых слова разобраны|новых слов разобрано}, сведено: {folded}",
        "vocabulary.capped": "{n:новое слово ждёт|новых слова ждут|новых слов ждут}: {why}",
        "episodes.done": "{n:день записан|дня записаны|дней записано}",
        "episodes.capped": "{n:день записан|дня записаны|дней записано}; остальные ждут: {why}",
        "rollup.done": "{n:период сведён|периода сведены|периодов сведено}",
        "rollup.capped": "{n:период сведён|периода сведены|периодов сведено}; остальные ждут: {why}",
        "maps.done": "Обзор и правила раскладки переписаны после изменений: {n:страница|страницы|страниц}",
        "profile.done": "Добавлено в профиль: {added:строка|строки|строк}; прочитано: {n:запись памяти|записи памяти|записей памяти}",
        "profile.capped": "{n:изменённая запись памяти ждёт|изменённые записи памяти ждут|изменённых записей памяти ждут}: {why}",
        "nudges.done": "{shown:подсказка показана|подсказки показаны|подсказок показано}, в очереди: {queued}",
        "brief.posted": "Сводка на {day} отправлена",
        "brief.quiet": "Сводка на {day} — в «Атласе»; уведомление после тихих часов",
        "brief.empty": "Сводка на {day}: ничего не требует внимания",
        "brief.prepared": "Сводка на {day} готова: {n:пункт|пункта|пунктов}",
        "review.done": "Неделя по {day}: {pages:страница|страницы|страниц}, {episodes:день записан|дня записаны|дней записано}, {threads:открытая тема|открытые темы|открытых тем}",
        "journal.merged": "Свёл {pages} в «{into}»",
        "journal.marked_same": "Вероятно, одно и то же: {pages}",
        "journal.split": "Разделил «{title}» на {n:часть|части|частей}",
        "journal.episode": "Записал {period}: «{title}»",
        "journal.episode.rewritten": "Переписал «{title}» без того, что вы убрали",
        "journal.episode.emptied": "Убрал «{title}» в архив: после вашего удаления в нём ничего не осталось",
        "archive.aftermath": "Ночной проход написал это заново из сообщений, которые вы убрали",
        "journal.vocabulary": "Слово «{word}» теперь значит «{into}»",
        "journal.map": "Переписал обзор и правила раскладки",
        "journal.profile": "В профиль {n:добавлена строка|добавлены строки|добавлено строк} из памяти чатов",
        "journal.digest": "Импорт «{title}»: {messages:сообщение|сообщения|сообщений} — в {episodes:день|дня|дней} и {pages:страницу|страницы|страниц}",
        "journal.removed.archive": "В архив по вашему слову: {pages:страница|страницы|страниц}, {raws:исходник отложен|исходника отложены|исходников отложено}. {why}",
        "journal.removed.delete": "Удалено навсегда по вашему слову: {pages:страница|страницы|страниц}, {raws:исходник|исходника|исходников}",
        "journal.struck": "Вычеркнул «{what}» из {pages:страницы|страниц|страниц}",
        "journal.changed": "{what}: {pages:страница|страницы|страниц}",
        "cluster.private": "Личные страницы",
        "cluster.unnamed": "Разное",
        "cluster.summary": "{n:страница|страницы|страниц} вокруг «{title}»",
        "cluster.private.summary": "{n:чувствительная страница|чувствительные страницы|чувствительных страниц}",
        "index.title": "Оглавление Атласа",
        "index.totals": "{n:страница|страницы|страниц}, {clusters:тема|темы|тем}",
        "index.empty": "Страниц пока нет.",
        "index.unclustered": "Вне тем",
        "index.aliases": "иначе",
        "sensitivity.private": "личное",
        "sensitivity.sensitive": "чувствительное",
        "months": "Январь,Февраль,Март,Апрель,Май,Июнь,Июль,Август,Сентябрь,Октябрь,Ноябрь,Декабрь",
        "months.of": "января,февраля,марта,апреля,мая,июня,июля,августа,сентября,октября,ноября,декабря",
        "date.day": "{day} {month} {year}",
        "date.week": "Неделя с {day} {month} {year}",
        "date.month": "{month} {year}",
        "date.quarter": "{q}-й квартал {year}",
    },
}


def plural(lang: str, n: int, forms: Sequence[str]) -> str:
    """The form of a noun for ``n``: English one|other, Russian one|few|many (1 страница, 2 страницы, 5 страниц,
    11 страниц, 21 страница)."""
    n = abs(int(n))
    if language(lang) == "ru" and len(forms) >= 3:
        if n % 10 == 1 and n % 100 != 11:
            return forms[0]
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return forms[1]
        return forms[2]
    return forms[0] if n == 1 else forms[-1]


def say(lang: str, key: str, **params: Any) -> str:
    """The sentence for ``key`` in ``lang`` (English when the language or the key is unknown). ``{n:a|b|c}`` is the
    count ``n`` followed by its noun's form."""
    table = TEXT.get(language(lang), TEXT["en"])
    template = table.get(key) or TEXT["en"][key]

    def counted(match: re.Match[str]) -> str:
        name = match.group(1)
        count = int(params.get(name) or 0)
        return f"{count} {plural(lang, count, match.group(2).split('|'))}"

    return _FORMS.sub(counted, template).format(**params)


def waiting(lang: str, reason: str) -> str:
    """Why background work stopped (the budget's ``refused``), as words."""
    key = f"wait.{reason or 'held'}"
    return say(lang, key if key in TEXT["en"] else "wait.held")


def day_title(value: date, lang: str) -> str:
    """A readable day ("1 января 2024", "1 January 2024"), never an ISO string."""
    months = say(lang, "months.of").split(",")
    return say(lang, "date.day", day=value.day, month=months[value.month - 1], year=value.year)


def period_title(level: str, start: date, lang: str) -> str:
    """The fallback title of an episode with nothing better to say: its period in words."""
    if level == "day":
        return day_title(start, lang)
    if level == "week":
        months = say(lang, "months.of").split(",")
        return say(lang, "date.week", day=start.day, month=months[start.month - 1], year=start.year)
    if level == "month":
        return say(lang, "date.month", month=say(lang, "months").split(",")[start.month - 1], year=start.year)
    return say(lang, "date.quarter", q=(start.month - 1) // 3 + 1, year=start.year)


def sensitivity_word(level: str, lang: str) -> str:
    return say(lang, f"sensitivity.{level}") if level in ("private", "sensitive") else ""


def list_names(names: Sequence[str], limit: int = 3) -> str:
    """A few names in guillemets, the rest counted: «A», «B» и ещё 2."""
    shown = ", ".join(f"«{n}»" for n in names[:limit])
    return shown + (f" +{len(names) - limit}" if len(names) > limit else "")


def kind_label(kind: str, labels: Mapping[str, Mapping[str, str]], lang: str) -> str:
    """The vocabulary's label of a kind in ``lang``; the word itself when the vocabulary has none."""
    found = labels.get(kind) or {}
    return str(found.get(f"label_{language(lang)}") or found.get("label_en") or kind)


__all__ = ["TEXT", "day_title", "kind_label", "list_names", "period_title", "plural", "say", "sensitivity_word", "waiting"]
