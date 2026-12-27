"""微信公众号「密令合集」相册爬取与解析。"""
from __future__ import annotations

import html as H
import json
import re
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime

ALBUM_BIZ = "MzI2MTM0MTY0OA=="
ALBUM_ID = "3864688279194861573"
_ALBUM_API = (
    "https://mp.weixin.qq.com/mp/appmsgalbum"
    f"?__biz={ALBUM_BIZ}&action=getalbum&album_id={ALBUM_ID}&f=json&count=20"
)
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
# 文章里「标橙为近期新增密令」用的颜色
_NEW_COLOR = "188, 89, 17"
_EXPIRY_HEADERS = ("截止时间", "生效时限")


@dataclass
class CodeEntry:
    code: str
    reward: str
    expiry: str
    new: bool
    article_title: str
    article_date: str
    article_url: str


def _get(url: str, timeout: float = 25.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Referer": "https://mp.weixin.qq.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def list_articles() -> list[dict]:
    """相册全部文章（新到旧）：msgid / idx / title / url / created。"""
    articles: list[dict] = []
    cursor: tuple[str, str] | None = None
    while True:
        url = _ALBUM_API + (f"&begin_msgid={cursor[0]}&begin_itemidx={cursor[1]}" if cursor else "")
        resp = json.loads(_get(url)).get("getalbum_resp") or {}
        batch = resp.get("article_list") or []
        for item in batch:
            articles.append({
                "msgid": str(item.get("msgid", "")),
                "idx": str(item.get("itemidx", "")),
                "title": H.unescape(str(item.get("title", ""))),
                "url": str(item.get("url", "")),
                "created": int(item.get("create_time") or 0),
            })
        if str(resp.get("continue_flag", "")) != "1" or not batch:
            break
        last = batch[-1]
        cursor = (str(last.get("msgid", "")), str(last.get("itemidx", "")))
    return articles


def _cell_text(fragment: str) -> str:
    parts = re.sub(r"<br\s*/?>|</p>|</section>", "\n", fragment, flags=re.I)
    parts = re.sub(r"<[^>]+>", "", parts)
    parts = H.unescape(parts)
    lines = [re.sub(r"\s+", " ", line).strip() for line in parts.split("\n")]
    return "、".join(line for line in lines if line)


def clean_expiry(text: str) -> str:
    """去掉截止日期中的「~」符号。"""
    return text.replace("~", "").replace("～", "").strip()


def _header_names(row: str) -> list[str]:
    cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
    return [re.sub(r"\s+", "", _cell_text(c)) for c in cells]


def parse_article(body: str, *, title: str = "", date: str = "", url: str = "") -> list[CodeEntry]:
    """从文章正文 HTML 中提取密令表格；只认表头含「密令文案」的表格。"""
    entries: list[CodeEntry] = []
    for table in re.findall(r"<table[^>]*>.*?</table>", body, re.S):
        rows = re.findall(r"<tr[^>]*>.*?</tr>", table, re.S)
        if not rows:
            continue
        headers = _header_names(rows[0])
        if not any("密令" in name for name in headers):
            continue
        expiry_last = bool(headers) and headers[-1] in _EXPIRY_HEADERS
        for row in rows[1:]:
            cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)
            if len(cells) < 2:
                continue
            code = _cell_text(cells[0])
            if not code or "密令" in code:
                continue
            if expiry_last and len(cells) >= 3:
                expiry = clean_expiry(_cell_text(cells[-1]))
                reward = "、".join(t for t in (_cell_text(c) for c in cells[1:-1]) if t)
            else:
                expiry = ""
                reward = "、".join(t for t in (_cell_text(c) for c in cells[1:]) if t)
            entries.append(CodeEntry(
                code=code, reward=reward, expiry=expiry,
                new=_NEW_COLOR in row,
                article_title=title, article_date=date, article_url=url,
            ))
    return entries


def fetch_article_codes(article: dict) -> list[CodeEntry]:
    """抓取单篇文章的密令表格；密令合集类文章若返回空结果（如触发风控/空页）会重试。"""
    title = article.get("title", "")
    date = datetime.fromtimestamp(article["created"]).strftime("%Y-%m-%d") if article.get("created") else ""
    attempts = 4 if "密令" in title else 1
    entries: list[CodeEntry] = []
    for attempt in range(attempts):
        page = _get(article["url"])
        start = page.find('id="js_content"')
        body = page[start:] if start >= 0 else ""
        entries = parse_article(body, title=title, date=date, url=article.get("url", ""))
        if entries or attempt == attempts - 1:
            break
        time.sleep(1.0 + attempt)
    return entries


def newer_articles(articles: list[dict], last_msgid: str) -> list[dict]:
    """首次（无记录）返回全部文章；之后只保留比 last_msgid 更新的文章，找不到记录时只取最新一篇。"""
    if not last_msgid:
        return list(articles)
    for index, article in enumerate(articles):
        if article["msgid"] == last_msgid:
            return articles[:index]
    return articles[:1]


def fetch_articles(articles: list[dict]) -> list[CodeEntry]:
    """抓取给定文章的密令，按密令去重（靠前的文章优先）。"""
    seen: set[str] = set()
    result: list[CodeEntry] = []
    for article in articles:
        for entry in fetch_article_codes(article):
            if entry.code in seen:
                continue
            seen.add(entry.code)
            result.append(entry)
        time.sleep(0.3)
    return result


def crawl(limit: int | None = 1) -> list[CodeEntry]:
    """抓取相册最新 limit 篇文章的密令（None 表示全部），按密令去重，新文章优先。"""
    articles = list_articles()
    if limit is not None:
        articles = articles[:limit]
    return fetch_articles(articles)


def expiry_date(expiry: str, article_date: str) -> date | None:
    """把「截止时间」解析成日期；「长期」或无法解析的返回 None。"""
    text = expiry.strip()
    if not text or "长期" in text:
        return None
    m = re.search(r"(\d{4})\s*[.\-/年]\s*(\d{1,2})\s*[.\-/月]\s*(\d{1,2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if not m:
        return None
    month, day = int(m.group(1)), int(m.group(2))
    try:
        published = date.fromisoformat(article_date) if article_date else None
    except ValueError:
        published = None
    year = published.year if published else date.today().year
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    # 未写年份：相对文章发布日期选最近的一年
    if published is not None and (published - d).days > 180:
        try:
            d = date(year + 1, month, day)
        except ValueError:
            return None
    return d


def is_expired(expiry: str, article_date: str, today: date | None = None) -> bool:
    """截止日期早于今天即视为已过期。"""
    d = expiry_date(expiry, article_date)
    return d is not None and d < (today or date.today())
