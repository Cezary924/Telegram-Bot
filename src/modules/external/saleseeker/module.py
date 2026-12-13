import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial

import requests
from bs4 import BeautifulSoup, Tag

from core.api import Button, Ctx, JobCtx, Module, Outcome, View, bold, escape, italic, labelled
from core.chart import canvas, date_axis, palette, picture

module = Module(name="saleseeker", place=37, is_guarded=True, notifications="name", tokens=["firecrawl_key"],
                icons={'name': "🏷️", 'add': "➕", 'products': "📜", 'chart': "📈", 'link': "🔗", 'remove': "🗑️",
                       'previous': "⬅️", 'next': "➡️"},
                endings={'how': "😊", 'saved': "✅", 'deleted': "✅", 'empty': "🤷", 'nothing': "🤷", 'no_offers': "🤷",
                         'gone': "💔", 'unreachable': "💔", 'failing': "💔", 'recovered': "✅"})

mark = "🏷️ "
marks = {'down': "⬇️ ", 'up': "⬆️ ", 'new': "🆕 ", 'lost': "💔 "}
interval = 60 * 60
recent = timedelta(minutes=30)
outdated = timedelta(hours=3)
single_margin = timedelta(hours=1)
failing_after = timedelta(hours=24)
news_kept = timedelta(hours=24)
missed_before_told = 2
refused_in_a_row = 3
pause = 3.0
product_limit = 20
page_size = 8
name_size = 100
title_size = 60
message_size = 3500
context_limit = 4
shown_shops = 40
told_shops = 10
query_size = 150
timeouts = (5, 20)
found_limit = 8
search_limit = 10
search_url = "https://api.firecrawl.dev/v2/search"
search_endings = (" ceneo.pl", " site:ceneo.pl")
product_url = "https://www.ceneo.pl/"
by_price = ";0280-0.htm"
least_reviews = 100
least_rating = 4.0
big_shops = {'al.to': "al.to", 'allegro.pl': "Allegro", 'amazon.pl': "Amazon", 'avans.pl': "Avans",
             'castorama.pl': "Castorama", 'decathlon.pl': "Decathlon", 'electro.pl': "Electro", 'empik.com': "Empik",
             'euro.com.pl': "RTV EURO AGD", 'hebe.pl': "Hebe", 'ikea.com': "IKEA", 'ikea.pl': "IKEA",
             'komputronik.pl': "Komputronik", 'leroymerlin.pl': "Leroy Merlin", 'mediaexpert.pl': "Media Expert",
             'mediamarkt.pl': "MediaMarkt", 'morele.net': "Morele", 'neonet.pl': "Neonet", 'notino.pl': "Notino",
             'obi.pl': "OBI", 'oleole.pl': "OleOle!", 'rossmann.pl': "Rossmann", 'sferis.pl': "Sferis",
             'smyk.com': "Smyk", 'superpharm.pl': "Super-Pharm", 'x-kom.pl': "x-kom", 'zalando.pl': "Zalando",
             'zooplus.pl': "zooplus"}
line_colors = [palette[name] for name in ("blue", "orange", "green", "yellow", "red")]
browser = {'User-Agent': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/139.0.0.0 Safari/537.36",
           'Accept': "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5", 'Accept-Language': "pl-PL,pl;q=0.9,en;q=0.8"}
link_pattern = re.compile(r"(?<![\w.-])(?:https?://)?(?:www\.|m\.)?ceneo\.pl/(\d{1,12})(?![\w/-])", re.IGNORECASE)
title_end = re.compile(r"\s+-\s+(?:opinie|cen[ay]|ceneo)\b.*$", re.IGNORECASE)
reviews_pattern = re.compile(r"(\d[\d\s]*) opini")
domain_pattern = re.compile(r"(?:\.(?:com|net|org))?\.[a-z]{2,4}$", re.IGNORECASE)
rest_pattern = re.compile(r"remainingInit\('(\d+clr;[^'\s]+)'\)")
found_key = "found"
changing = threading.Lock()


class Missing(Exception):
    pass


class Full(Exception):
    pass


@dataclass(frozen=True)
class Offer:
    shop: str
    price: int
    is_big: bool


@dataclass(frozen=True)
class Page:
    name: str
    offers: list[Offer]
    rest: str = ""


@dataclass(frozen=True)
class Change:
    kind: str
    shop: str
    price: int = 0
    before: int = 0


@dataclass(frozen=True)
class Low:
    moment: str
    shop: str
    price: int | None


@dataclass(frozen=True)
class Step:
    start: datetime
    end: datetime
    shop: str
    price: int


@dataclass
class News:
    changes: dict[int, list[Change]] = field(default_factory=dict)
    failing: set[int] = field(default_factory=set)
    recovered: set[int] = field(default_factory=set)

    @property
    def products(self) -> set[int]:
        return set(self.changes) | self.failing | self.recovered


def now_moment() -> str:
    return datetime.now().isoformat(timespec="seconds")


def shown(moment: str) -> str:
    return moment.replace("T", " ")[:16]


def price_text(price: int) -> str:
    return ("{:.2f} zł" if price % 100 else "{:.0f} zł").format(price / 100)


def shortened(text: str, size: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= size else line[:size - 1].rstrip() + "…"


def shop_name(shop: str) -> str:
    return big_shops.get(shop.lower(), domain_pattern.sub("", shop))


# ----- reading Ceneo -----

def attribute(tag: Tag, name: str) -> str:
    value = tag.get(name)
    return value if isinstance(value, str) else ""


def text_of(tag: Tag | None) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag is not None else ""


def price_of(tag: Tag) -> int | None:
    found = tag.select_one(".price")
    digits = re.sub(r"\s", "", found.get_text()).replace(",", ".") if found is not None else ""
    try:
        return round(float(digits) * 100) or None
    except (ValueError, OverflowError):
        return None


def is_big(tag: Tag, shop: str) -> bool:
    if shop.lower() in big_shops:
        return True
    reviews = reviews_pattern.search(text_of(tag.select_one(".product-offer__rating .link")))
    rating = re.match(r"\d+(?:\.\d+)?", attribute(tag, "data-seorating"))
    return reviews is not None and rating is not None and float(rating[0]) >= least_rating \
        and int("".join(reviews[1].split())) >= least_reviews


def offer_of(tag: Tag) -> Offer | None:
    logo = tag.select_one(".store-logo img")
    shop = " ".join(attribute(logo, "alt").split()) if logo is not None else ""
    price = price_of(tag)
    return Offer(shop, price, is_big(tag, shop)) if shop and price is not None else None


def offers_in(soup: BeautifulSoup, place: str) -> list[Offer]:
    cheapest: dict[str, Offer] = {}
    for offer in sorted(filter(None, map(offer_of, soup.select(place + " .product-offer__container"))),
                        key=lambda found: found.price):
        cheapest.setdefault(offer.shop, offer)
    return list(cheapest.values())


def soup_of(content: bytes) -> BeautifulSoup:
    return BeautifulSoup(content.decode("utf-8", "replace"), "html.parser")


def page_of(content: bytes) -> Page:
    soup = soup_of(content)
    name = text_of(soup.select_one("h1.product-top__product-info__name"))
    if not name:
        raise ValueError("the page carries no product")
    offers = offers_in(soup, ".product-offers--standard")
    if not offers and (soup.select_one(".product-offers--standard .product-offer__container") is not None
                       or b'"AggregateOffer"' in content):
        raise ValueError("the offers on the page cannot be read")
    rest = rest_pattern.search(content.decode("utf-8", "replace"))
    if rest is None and soup.select_one(".show-remaining-offers") is not None:
        raise ValueError("the page does not tell where the other offers are")
    return Page(shortened(name, name_size), offers, rest[1].replace("\\u0026", "&") if rest else "")


def http_get(url: str) -> requests.Response:
    return requests.get(url, headers=browser, timeout=timeouts, allow_redirects=False)


def read_page(product: int) -> Page:
    response = http_get(product_url + str(product) + by_price)
    if response.status_code in (301, 404, 410):
        raise Missing("there is no product " + str(product))
    response.raise_for_status()
    page = page_of(response.content)
    if not page.rest:
        return page
    response = http_get(product_url + page.rest)
    response.raise_for_status()
    offers = offers_in(soup_of(response.content), ".js_async-offers-container-standard")
    if len(offers) < len(page.offers):
        raise ValueError("the other offers cannot be read")
    return Page(page.name, offers)


# ----- looking for a product -----

def linked(text: str) -> int | None:
    found = link_pattern.search(text)
    return int(found[1]) if found else None


def http_search(query: str, key: str = "") -> requests.Response:
    return requests.post(search_url, json={'query': query, 'limit': search_limit, 'location': "Poland"},
                         headers={'Authorization': "Bearer " + key} if key else None, timeout=timeouts)


def results_of(payload) -> list[tuple[int, str]]:
    data = payload.get('data') if isinstance(payload, dict) else None
    listed = data.get('web') if isinstance(data, dict) else None
    found = []
    for item in listed if isinstance(listed, list) else []:
        product = linked(str(item.get('url') or "")) if isinstance(item, dict) else None
        name = title_end.sub("", str(item.get('title') or "")) if product else ""
        if product and name.strip():
            found.append((product, shortened(name, name_size)))
    return found


def searched(ctx: Ctx, query: str) -> list[tuple[int, str]]:
    found: dict[int, str] = {}
    for ending in search_endings:
        try:
            response = http_search(query + ending)
            if response.status_code in (401, 402, 429) and ctx.has_token("firecrawl_key"):
                response = http_search(query + ending, ctx.token("firecrawl_key"))
            response.raise_for_status()
            results = results_of(response.json())
        except (requests.RequestException, ValueError):
            if not found:
                raise
            break
        for product, name in results:
            found.setdefault(product, name)
    return list(found.items())[:found_limit]


def looked_up(ctx: Ctx, text: str) -> tuple[list[tuple[int, str]], str]:
    query = " ".join(text.split())
    product = linked(query)
    if product is None and not 0 < len(query) <= query_size:
        return [], ctx.t("core:form.length", low="1", high=str(query_size))
    try:
        found = searched(ctx, query) if product is None else [(product, named(ctx, product))]
    except Missing:
        return [], ctx.t("nothing")
    except (requests.RequestException, ValueError) as error:
        return [], unreachable(ctx, error)
    return found, "" if found else ctx.t("nothing")


def unreachable(ctx: Ctx, error: Exception) -> str:
    ctx.error("Could not look for a product - " + type(error).__name__,
              "" if isinstance(error, requests.RequestException) else str(error))
    return ctx.t("unreachable")


# ----- tables -----

def table(ctx: Ctx | JobCtx, name: str) -> str:
    return ctx.db.table(name)


def product_of(ctx: Ctx | JobCtx, product: int):
    return ctx.db.query_one("SELECT * FROM " + table(ctx, "products") + " WHERE id = ?;", (product,))


def watched(ctx: Ctx) -> list:
    return ctx.db.query_all("SELECT product.* FROM " + table(ctx, "products") + " AS product JOIN " +
                            table(ctx, "watchers") + " AS watcher ON watcher.product_id = product.id "
                            "WHERE watcher.user_id = ? ORDER BY watcher.added_at DESC, product.id;", (ctx.user.id,))


def watched_one(ctx: Ctx, product: int):
    return ctx.db.query_one("SELECT product.* FROM " + table(ctx, "products") + " AS product JOIN " +
                            table(ctx, "watchers") + " AS watcher ON watcher.product_id = product.id "
                            "WHERE watcher.user_id = ? AND product.id = ?;", (ctx.user.id, product))


def offers_of(ctx: Ctx, product: int) -> list:
    return ctx.db.query_all("SELECT offer.shop, offer.price FROM " + table(ctx, "offers") + " AS offer JOIN " +
                            table(ctx, "products") + " AS product ON product.id = offer.product_id "
                            "WHERE product.id = ? AND offer.seen_at = product.checked_at "
                            "ORDER BY offer.price, offer.shop;", (product,))


def lowest_of(ctx: Ctx, product: int):
    return ctx.db.query_one("SELECT price, changed_at FROM " + table(ctx, "prices") +
                            " WHERE product_id = ? AND price IS NOT NULL ORDER BY price, id LIMIT 1;", (product,))


def named(ctx: Ctx, product: int) -> str:
    row = product_of(ctx, product)
    return row['name'] if row is not None else read_page(product).name


def note(ctx: Ctx | JobCtx, product: int, shop: str, price: int | None, now: str) -> None:
    ctx.db.execute("INSERT INTO " + table(ctx, "prices") + " (product_id, shop, price, changed_at) "
                   "VALUES (?, ?, ?, ?);", (product, shop, price, now))


def store(ctx: Ctx | JobCtx, product: int, page: Page, now: str) -> list[Change]:
    known = {row['shop']: row for row in ctx.db.query_all("SELECT * FROM " + table(ctx, "offers") +
                                                          " WHERE product_id = ?;", (product,))}
    changes = []
    for offer in page.offers:
        row = known.pop(offer.shop, None)
        if row is None and not offer.is_big:
            continue
        ctx.db.execute("INSERT OR REPLACE INTO " + table(ctx, "offers") + " (product_id, shop, price, seen_at) "
                       "VALUES (?, ?, ?, ?);", (product, offer.shop, offer.price, now))
        if row is None or row['price'] != offer.price:
            note(ctx, product, offer.shop, offer.price, now)
        if row is None:
            changes.append(Change("new", offer.shop, offer.price))
        elif row['price'] != offer.price:
            changes.append(Change("down" if offer.price < row['price'] else "up", offer.shop, offer.price,
                                  row['price']))
    for shop, row in known.items():
        if row['missed'] + 1 < missed_before_told:
            ctx.db.execute("UPDATE " + table(ctx, "offers") + " SET missed = missed + 1 "
                           "WHERE product_id = ? AND shop = ?;", (product, shop))
            continue
        ctx.db.execute("DELETE FROM " + table(ctx, "offers") + " WHERE product_id = ? AND shop = ?;", (product, shop))
        note(ctx, product, shop, None, now)
        changes.append(Change("lost", shop))
    ctx.db.execute("UPDATE " + table(ctx, "products") + " SET name = ?, checked_at = ?, failed_since = NULL, "
                   "is_failure_told = 0 WHERE id = ?;", (page.name, now, product))
    return changes


def is_full(ctx: Ctx) -> bool:
    return len(watched(ctx)) >= product_limit


def is_outdated(row: sqlite3.Row) -> bool:
    return row['failed_since'] is None and datetime.fromisoformat(row['checked_at']) < datetime.now() - outdated


def watch(ctx: Ctx, product: int) -> None:
    row = product_of(ctx, product)
    page = read_page(product) if row is None or is_outdated(row) else None
    with changing, ctx.db.together():
        if is_full(ctx):
            raise Full
        row, now = product_of(ctx, product), now_moment()
        if row is not None and page is not None and is_outdated(row):
            store(ctx, product, page, now)
        if row is None:
            if page is None:
                raise ValueError("the product has just been forgotten")
            ctx.db.execute("INSERT INTO " + table(ctx, "products") + " (id, name, checked_at) VALUES (?, ?, ?);",
                           (product, page.name, now))
            store(ctx, product, page, now)
        ctx.db.execute("INSERT OR IGNORE INTO " + table(ctx, "watchers") + " (user_id, product_id, added_at) "
                       "VALUES (?, ?, ?);", (ctx.user.id, product, now))
    ctx.log("Product added")


def forget_unwatched(ctx: Ctx | JobCtx) -> None:
    ctx.db.execute("DELETE FROM " + table(ctx, "products") + " WHERE id NOT IN (SELECT product_id FROM " +
                   table(ctx, "watchers") + ");")


def unwatch(ctx: Ctx, product: int) -> None:
    with changing:
        ctx.db.execute("DELETE FROM " + table(ctx, "watchers") + " WHERE user_id = ? AND product_id = ?;",
                       (ctx.user.id, product))
        forget_unwatched(ctx)
    ctx.log("Product deleted")


# ----- menu -----

@module.command("saleseeker")
def command_saleseeker(ctx: Ctx) -> View:
    return menu(ctx)


@module.view("menu")
def menu(ctx: Ctx) -> View:
    buttons = [Button(ctx.t("add"), "add")]
    if watched(ctx):
        buttons.append(Button(ctx.t("products"), "products"))
    return View(text=ctx.t("how"), buttons=buttons)


# ----- adding -----

@module.callback("add")
def open_add(ctx: Ctx) -> View:
    if is_full(ctx):
        return ctx.retry(ctx.t("full", limit=product_limit))
    return add(ctx)


@module.view("add", parent="menu", title="add")
def add(ctx: Ctx) -> View:
    return View(text=ctx.t("ask"))


@module.state("add", is_background=True)
@module.state("found", is_background=True)
def take_product(ctx: Ctx) -> View:
    product = linked(ctx.text)
    if product is not None:
        return taken(ctx, product)
    results, problem = looked_up(ctx, ctx.text)
    if problem:
        return ctx.retry(problem)
    ctx.state.set(found_key, json.dumps(results))
    return found_screen(ctx)


@module.view("found", parent="add")
def found_screen(ctx: Ctx) -> View:
    results = json.loads(ctx.state.get(found_key) or "[]")
    return View(text=ctx.t("pick_found"), buttons=[Button(escape(name), "take", product) for product, name in results])


@module.callback("take", is_background=True)
def take(ctx: Ctx) -> View:
    return taken(ctx, wanted_number(ctx))


def taken(ctx: Ctx, product: int) -> View:
    if watched_one(ctx, product) is not None:
        return ctx.retry(ctx.t("already"))
    if is_full(ctx):
        return ctx.retry(ctx.t("full", limit=product_limit))
    try:
        watch(ctx, product)
    except Full:
        return ctx.retry(ctx.t("full", limit=product_limit))
    except Missing:
        return ctx.retry(ctx.t("nothing"))
    except (requests.RequestException, ValueError) as error:
        return ctx.retry(unreachable(ctx, error))
    ctx.state.delete(found_key)
    ctx.close_screen()
    return View(text=saved_text(ctx, product))


def saved_text(ctx: Ctx, product: int) -> str:
    row = watched_one(ctx, product)
    return ctx.t("gone") if row is None else ctx.t("saved") + "\n\n" + details(ctx, row)


# ----- products -----

def wanted_number(ctx: Ctx) -> int:
    return int(ctx.arguments[0]) if ctx.arguments and ctx.arguments[0].isdigit() else 0


def label(ctx: Ctx, row) -> str:
    offers = offers_of(ctx, row['id'])
    return escape((price_text(offers[0]['price']) + " - " if offers else "") + row['name'])


def details(ctx: Ctx, row) -> str:
    offers, lowest = offers_of(ctx, row['id']), lowest_of(ctx, row['id'])
    lines: list[str] = [bold(row['name'])]
    lines += [labelled(shop_name(offer['shop']), price_text(offer['price'])) for offer in offers[:shown_shops]]
    if len(offers) > shown_shops:
        lines.append("…")
    if not offers:
        lines.append(ctx.t("no_offers"))
    lines.append("")
    if lowest is not None:
        lines.append(labelled(ctx.t("labels.lowest"), price_text(lowest['price']) + " (" + shown(lowest['changed_at'])
                              + ")"))
    return "\n".join(lines + [labelled(ctx.t("labels.checked"), shown(row['checked_at']))])


@module.callback("products")
def open_products(ctx: Ctx) -> View:
    return products(ctx)


@module.view("products", parent="menu", title="products")
def products(ctx: Ctx) -> View:
    rows = watched(ctx)
    if not rows:
        return View(text=ctx.t("empty"))
    pages = -(-len(rows) // page_size)
    page = min(wanted_number(ctx), pages - 1)
    buttons = [Button(label(ctx, row), "one", row['id']) for row in rows[page * page_size:(page + 1) * page_size]]
    if pages > 1:
        buttons += [Button(ctx.t("previous"), "products", max(0, page - 1)),
                    Button(ctx.t("next"), "products", min(pages - 1, page + 1))]
    return View(text=ctx.t("pick.text") + "\n"
                + ctx.t("pick.page", page=italic(page + 1), pages=italic(pages), total=italic(len(rows))),
                buttons=buttons, argument=str(page))


@module.callback("one")
def open_one(ctx: Ctx) -> View:
    return one(ctx)


@module.view("one", parent="products", title="one")
def one(ctx: Ctx) -> View:
    product = wanted_number(ctx)
    row = watched_one(ctx, product)
    if row is None:
        return gone(ctx)
    return View(text=details(ctx, row),
                buttons=[Button(ctx.t("chart"), "chart", product),
                         Button(ctx.t("link"), url=product_url + str(product)),
                         Button(ctx.t("remove"), "remove", product)],
                argument=str(product))


@module.callback("remove")
def open_remove(ctx: Ctx) -> View:
    return removal(ctx)


@module.view("remove", parent="one", title="remove")
def removal(ctx: Ctx) -> View:
    product = wanted_number(ctx)
    row = watched_one(ctx, product)
    if row is None:
        return gone(ctx)
    return View(text=ctx.t("sure") + "\n" + bold(row['name']),
                buttons=[Button(ctx.t("core:yes_button"), "remove_confirmed", product)], argument=str(product))


@module.callback("remove_confirmed")
def confirm_remove(ctx: Ctx) -> View:
    product = wanted_number(ctx)
    if watched_one(ctx, product) is None:
        return gone(ctx)
    unwatch(ctx, product)
    ctx.close_screen()
    return View(text=ctx.t("deleted"))


def gone(ctx: Ctx) -> View:
    ctx.close_screen()
    return View(text=ctx.t("gone"))


# ----- the chart -----

def lowest_over_time(ctx: Ctx, product: int) -> list[Low]:
    prices: dict[str, int] = {}
    lows: dict[str, Low] = {}
    leader = ""
    for row in ctx.db.query_all("SELECT shop, price, changed_at FROM " + table(ctx, "prices") +
                                " WHERE product_id = ? ORDER BY id;", (product,)):
        prices.pop(row['shop'], None)
        if row['price'] is not None:
            prices[row['shop']] = row['price']
        lows[row['changed_at']] = Low(row['changed_at'], "", None)
        if prices:
            lowest = min(prices.values())
            leader = leader if prices.get(leader) == lowest else min(shop for shop in prices if prices[shop] == lowest)
            lows[row['changed_at']] = Low(row['changed_at'], leader, lowest)
    found: list[Low] = []
    for low in lows.values():
        if not found or (found[-1].shop, found[-1].price) != (low.shop, low.price):
            found.append(low)
    return found


def colors_of(steps: list[Step]) -> dict[str, str]:
    lasting: dict[str, timedelta] = {}
    for step in steps:
        lasting[step.shop] = lasting.get(step.shop, timedelta()) + (step.end - step.start)
    return dict(zip(sorted(lasting, key=lambda shop: lasting[shop], reverse=True), line_colors))


def steps_of(lows: list[Low], end: str) -> list[Step]:
    ends = [low.moment for low in lows[1:]] + [end]
    return [Step(datetime.fromisoformat(low.moment), datetime.fromisoformat(until), shop_name(low.shop),
                 low.price) for low, until in zip(lows, ends) if low.price is not None]


def draw(steps: list[Step], title: str, others: str) -> bytes:
    figure, axes = canvas(title, "zł")
    for step, following in zip(steps, steps[1:]):
        if step.end == following.start:
            axes.plot([step.end, step.end], [step.price / 100, following.price / 100], color=palette['axis'],
                      linewidth=1)
    colors = colors_of(steps)
    labels = list(colors) + ([others] if any(step.shop not in colors for step in steps) else [])
    for name in labels:
        color = colors.get(name, palette['muted'])
        axes.plot([], [], color=color, linewidth=2, marker="o", markersize=5, label=name)
        for step in steps:
            if step.shop == name or name == others and step.shop not in colors:
                axes.plot([step.start, step.end], [step.price / 100] * 2, color=color, linewidth=2, marker="o",
                          markersize=5, markevery=[0])
    axes.legend(frameon=False, loc="upper left", bbox_to_anchor=(1, 1), labelcolor=palette['ink'], fontsize=8)
    if steps[0].start == steps[-1].end:
        around = [steps[0].start - single_margin, steps[0].start + single_margin]
        axes.plot(around, [steps[0].price / 100] * 2, alpha=0)
    date_axis(axes)
    return picture(figure)


@module.callback("chart", is_background=True)
def open_chart(ctx: Ctx) -> View:
    return chart(ctx)


@module.view("chart", parent="one", title="chart")
def chart(ctx: Ctx) -> View:
    product = wanted_number(ctx)
    row = watched_one(ctx, product)
    if row is None:
        return gone(ctx)
    lows = lowest_over_time(ctx, product)
    if not lows:
        return View(text=ctx.t("no_offers"), argument=str(product))
    steps = steps_of(lows, row['checked_at'])
    ctx.log("Price chart shown")
    lines: list[str] = [ctx.t("chart_text")]
    lines += [escape(shown(step.start.isoformat()) + " - " + price_text(step.price) + " (" + step.shop + ")")
              for step in steps]
    return View(text="\n".join(lines),
                photo=draw(steps, shortened(row['name'], title_size), ctx.t("other_shops")), argument=str(product))


# ----- assistant -----

def prices_text(ctx: Ctx, row) -> dict:
    lowest = lowest_of(ctx, row['id'])
    prices: dict[str, float] = {}
    for offer in offers_of(ctx, row['id'])[:told_shops]:
        prices.setdefault(shop_name(offer['shop']), offer['price'] / 100)
    return {'product_id': row['id'], 'name': row['name'], 'checked_at': shown(row['checked_at']), 'prices_pln': prices,
            'lowest_so_far_pln': lowest['price'] / 100 if lowest is not None else None}


@module.action("find", parameters={'product': str})
def act_find(ctx: Ctx, product: str) -> Outcome:
    results, problem = looked_up(ctx, product)
    if problem:
        return Outcome.refused(problem)
    return Outcome.done([{'product_id': number, 'name': name} for number, name in results])


@module.action("add", parameters={'product_id': int}, is_confirmed=True)
def act_add(ctx: Ctx, product_id: int) -> Outcome:
    if watched_one(ctx, product_id) is not None:
        return Outcome.refused(ctx.t("already"))
    if is_full(ctx):
        return Outcome.refused(ctx.t("full", limit=product_limit))
    try:
        name = named(ctx, product_id)
    except Missing:
        return Outcome.refused(ctx.t("missing"))
    except (requests.RequestException, ValueError) as error:
        return Outcome.refused(unreachable(ctx, error))
    return Outcome.ask(ctx.t("add_sure") + "\n" + bold(name), partial(added, ctx, product_id))


def added(ctx: Ctx, product: int) -> str:
    try:
        watch(ctx, product)
    except Full:
        return ctx.t("full", limit=product_limit)
    except (Missing, requests.RequestException, ValueError) as error:
        return unreachable(ctx, error)
    return saved_text(ctx, product)


@module.action("list")
def act_list(ctx: Ctx) -> Outcome:
    return Outcome.done([prices_text(ctx, row) for row in watched(ctx)])


@module.action("delete", parameters={'product_id': int}, is_confirmed=True)
def act_delete(ctx: Ctx, product_id: int) -> Outcome:
    row = watched_one(ctx, product_id)
    if row is None:
        return Outcome.refused(ctx.t("missing"))
    return Outcome.ask(ctx.t("sure") + "\n" + bold(row['name']), partial(deleted, ctx, product_id))


def deleted(ctx: Ctx, product: int) -> str:
    unwatch(ctx, product)
    return ctx.t("deleted")


@module.context()
def summary(ctx: Ctx) -> str:
    rows = watched(ctx)[:context_limit]
    return ctx.t("watching") + ":\n" + "\n".join(label(ctx, row) for row in rows) if rows else ""


# ----- checking -----

@module.job(interval=interval, name="check", is_aligned=True)
def check_prices(ctx: JobCtx) -> None:
    forget_unwatched(ctx)
    now = datetime.now()
    pages = read_due(ctx, now)
    news = News()
    with changing, ctx.db.together():
        for product, page in pages.items():
            take_news(ctx, news, product, page, now)
        if news.products:
            keep(ctx, news, now)
    if pages:
        unread = sum(page is None for page in pages.values())
        ctx.log("Prices of " + str(len(pages) - unread) + " products checked, " + str(unread) + " unread")
    tell(ctx, now)


def wanted_by_someone(ctx: JobCtx) -> set[int]:
    rows = ctx.db.query_all("SELECT user_id, product_id FROM " + table(ctx, "watchers") + ";")
    allowed = {user_id for user_id in {row['user_id'] for row in rows} if ctx.can_use(user_id)}
    return {row['product_id'] for row in rows if row['user_id'] in allowed}


def read_due(ctx: JobCtx, now: datetime) -> dict[int, Page | None]:
    rows = ctx.db.query_all("SELECT id FROM " + table(ctx, "products") + " WHERE checked_at <= ? "
                            "ORDER BY RANDOM();",
                            ((now - recent).isoformat(timespec="seconds"),))
    wanted = wanted_by_someone(ctx)
    pages: dict[int, Page | None] = {}
    for row in rows:
        if row['id'] in wanted:
            pages[row['id']] = None
    refused = 0
    for number, product in enumerate(pages):
        if number:
            time.sleep(pause)
        try:
            pages[product] = read_page(product)
            refused = 0
        except Missing as error:
            ctx.error("Could not read the prices", str(error))
        except (requests.RequestException, ValueError) as error:
            refused += 1
            ctx.error("Could not read the prices - " + type(error).__name__, str(error))
            if refused >= refused_in_a_row:
                break
    return pages


def take_news(ctx: JobCtx, news: News, product: int, page: Page | None, now: datetime) -> None:
    row, moment = product_of(ctx, product), now.isoformat(timespec="seconds")
    if row is None or row['checked_at'] > moment:
        return
    if page is not None:
        changes = store(ctx, product, page, moment)
        if changes:
            news.changes[product] = changes
        if row['is_failure_told']:
            news.recovered.add(product)
        return
    since = row['failed_since'] or moment
    is_told = row['is_failure_told'] or now - datetime.fromisoformat(since) >= failing_after
    ctx.db.execute("UPDATE " + table(ctx, "products") + " SET failed_since = ?, is_failure_told = ? WHERE id = ?;",
                   (since, int(is_told), product))
    if is_told and not row['is_failure_told']:
        news.failing.add(product)


# ----- notifying -----

def change_line(ctx: JobCtx, language: str, change: Change) -> str:
    told = ctx.t("change." + change.kind, language, price=price_text(change.before))
    if not change.price:
        return marks[change.kind] + labelled(shop_name(change.shop), told)
    return marks[change.kind] + labelled(shop_name(change.shop), price_text(change.price)) + " (" + told + ")"


def blocks_of(ctx: JobCtx, language: str, names: dict[int, str], news: News) -> list[str]:
    blocks = ["\n".join([bold(name)] + [change_line(ctx, language, change) for change in news.changes[product]])
              for product, name in names.items() if product in news.changes]
    for key, told in (("failing", news.failing), ("recovered", news.recovered)):
        listed = [bold(name) for product, name in names.items() if product in told]
        if listed:
            blocks.append("\n".join([ctx.t(key, language)] + listed))
    return blocks


def joined(pieces: list[str], separator: str) -> list[str]:
    found: list[str] = []
    for piece in pieces:
        if found and len(found[-1]) + len(piece) <= message_size:
            found[-1] += separator + piece
        else:
            found.append(piece)
    return found


def messages_of(blocks: list[str]) -> list[str]:
    return joined([part for block in blocks for part in joined(block.split("\n"), "\n")], "\n\n")


def keep(ctx: JobCtx, news: News, now: datetime) -> None:
    watching: dict[int, dict[int, str]] = {}
    for row in ctx.db.query_all("SELECT watcher.user_id, product.id, product.name FROM " + table(ctx, "watchers") +
                                " AS watcher JOIN " + table(ctx, "products") + " AS product "
                                "ON product.id = watcher.product_id ORDER BY watcher.added_at DESC, product.id;"):
        if row['id'] in news.products:
            watching.setdefault(row['user_id'], {})[row['id']] = row['name']
    for user_id, names in watching.items():
        language = ctx.language_of(user_id)
        for text in messages_of(blocks_of(ctx, language, names, news)):
            ctx.db.execute("INSERT INTO " + table(ctx, "news") + " (user_id, text, created_at) VALUES (?, ?, ?);",
                           (user_id, mark + "<b>" + ctx.t("title", language) + ":</b>\n\n" + text,
                            now.isoformat(timespec="seconds")))


def tell(ctx: JobCtx, now: datetime) -> None:
    ctx.db.execute("DELETE FROM " + table(ctx, "news") + " WHERE created_at < ?;",
                   ((now - news_kept).isoformat(timespec="seconds"),))
    told, waiting = set(), set()
    for row in ctx.db.query_all("SELECT * FROM " + table(ctx, "news") + " ORDER BY id;"):
        if row['user_id'] in waiting:
            continue
        if ctx.can_use(row['user_id']):
            if not ctx.send(row['user_id'], View(text=row['text'])):
                waiting.add(row['user_id'])
                continue
            told.add(row['user_id'])
        ctx.db.execute("DELETE FROM " + table(ctx, "news") + " WHERE id = ?;", (row['id'],))
    if told:
        ctx.log("Price news sent to " + str(len(told)) + " people")
