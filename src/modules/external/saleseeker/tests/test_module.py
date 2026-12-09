import threading
from datetime import datetime, timedelta

import pytest
import requests
from matplotlib.figure import Figure

from core.api import Ctx, JobCtx, Role, User
from core.testing import make_callback, make_message, not_none, printed
from modules.external.saleseeker import module as tracker

product_1 = 12345678
product_2 = 12345679
name_1 = "Product 1"
name_2 = "Product 2"
rest_url = "https://www.ceneo.pl/12345678clr;0280-0.htm?async=OffersGroupRemaining&urlcs=MPx_C-1"


def offer(shop: str, price: str, reviews: str = "5 276 opinii", rating: str = "4.64/4") -> str:
    logo = '<img alt="' + shop + '">' if shop else ""
    return ('<div class="product-offer__container" data-seorating="' + rating + '"><a class="store-logo">' + logo +
            '</a><div class="product-offer__rating"><span class="stars">Ocena 4,6 / 5</span><span class="link">'
            + reviews + '</span></div><span class="price"><span class="value">' + price + '</span></span></div>')


def page(*offers: str, name: str = name_1, rest: str = "") -> bytes:
    return ('<h1 class="product-top__product-info__name">' + name + '</h1><section class="product-offers '
            'product-offers--standard">' + "".join(offers) + '</section>' + rest).encode()


def shortened_page(*offers: str) -> bytes:
    return page(*offers, rest='<div class="show-remaining-offers"></div><script>$(".js").remainingInit(\'12345678clr;'
                              '0280-0.htm?async=OffersGroupRemaining\\u0026urlcs=MPx_C-1\');</script>')


def whole_list(*offers: str) -> bytes:
    return ('<div class="js_async-offers-container-standard">' + "".join(offers) + '</div>').encode()


class Answer:
    def __init__(self, content: bytes = b"", status: int = 200, payload=None) -> None:
        self.content = content
        self.status_code = status
        self.payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.payload


class Ceneo:
    def __init__(self) -> None:
        self.pages: dict[int, bytes] = {
            product_1: page(offer("x-kom.pl", "1 099,00"), offer("empik.com", "1\xa0069,99")),
            product_2: page(offer("x-kom.pl", "1 199,00"), name=name_2)}
        self.lists: dict[str, bytes] = {}
        self.results: list[dict] = [
            {'url': "https://www.ceneo.pl/12345678?srsltid=abc", 'title': name_1 + " - Opinie i ceny na ..."},
            {'url': "https://www.ceneo.pl/12345679", 'title': name_2 + " - Ceneo.pl"},
            {'url': "https://www.ceneo.pl/oferty/product", 'title': "Products"},
            {'url': "https://example.com/12345678", 'title': "Elsewhere"}]
        self.asked: list[str] = []
        self.queries: list[tuple[str, str]] = []
        self.statuses: list[int] = []
        self.is_down = False

    def get(self, url: str) -> Answer:
        self.asked.append(url)
        if self.is_down:
            raise requests.ConnectionError("no route")
        if "clr;" in url:
            return Answer(self.lists[url]) if url in self.lists else Answer(status=500)
        product = int(url.removeprefix(tracker.product_url).split(";")[0])
        return Answer(self.pages[product]) if product in self.pages else Answer(status=301)

    def search(self, query: str, key: str = "") -> Answer:
        self.queries.append((query, key))
        if self.is_down:
            raise requests.ConnectionError("no route")
        status = self.statuses.pop(0) if self.statuses else 200
        return Answer(status=status, payload={'data': {'web': self.results}})


@pytest.fixture
def ceneo(app, monkeypatch) -> Ceneo:
    found = Ceneo()
    monkeypatch.setattr(tracker, "http_get", found.get)
    monkeypatch.setattr(tracker, "http_search", found.search)
    monkeypatch.setattr(tracker, "pause", 0)
    monkeypatch.setattr(tracker, "recent", timedelta(0))
    app.storage.users.save(2, "Second", "Last", "second")
    app.storage.users.set_consent(2, True)
    app.storage.access.allow(2, "saleseeker", True)
    app.storage.settings.set_language(2, "en")
    return found


def send(app, text: str, user_id: int = 1) -> None:
    app.router.handle_message(make_message(text, user_id))
    app.router.wait_for_tasks()


def click(app, bot, action: str, user_id: int = 1) -> None:
    app.router.handle_callback(make_callback("saleseeker:" + action, user_id, bot.last.message_id))
    app.router.wait_for_tasks()


def context(app, user_id: int = 1, language: str = "en") -> Ctx:
    return Ctx(app.services, not_none(app.registry.get("saleseeker")),
               User(user_id, "First", "Last", "username", Role.GUEST, language, True))


def follow(app, bot, product: int = product_1, user_id: int = 1) -> None:
    send(app, "/saleseeker", user_id)
    click(app, bot, "add", user_id)
    send(app, "https://www.ceneo.pl/" + str(product), user_id)


def rows(app, name: str) -> list:
    return app.storage.database.query_all("SELECT * FROM " + app.storage.for_module("saleseeker").table(name) + ";")


def check(app) -> None:
    tracker.check_prices(JobCtx(app.services, not_none(app.registry.get("saleseeker"))))


def age(app, hours: int) -> None:
    moment = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    app.storage.database.execute("UPDATE module_saleseeker_products SET failed_since = ? "
                                 "WHERE failed_since IS NOT NULL;", (moment,))


def news(app, bot) -> list[str]:
    bot.clear()
    check(app)
    return bot.texts()


def buttons(bot) -> list[str]:
    return [text for text, _ in bot.last.buttons]


# ----- reading Ceneo -----

def test_the_page_gives_the_name_and_the_cheapest_offer_of_each_shop():
    found = tracker.page_of(page(offer("x-kom.pl", "1 099,00"), offer("empik.com", "1\xa0069,99"),
                                 offer("x-kom.pl", "1 050,50")))
    assert found.name == name_1
    assert [(one.shop, one.price) for one in found.offers] == [("x-kom.pl", 105050), ("empik.com", 106999)]
    assert found.rest == ""


@pytest.mark.parametrize("shop, reviews, rating, expected", [
    ("shop.pl", "100 opinii", "4.0/4", True),
    ("shop.pl", "5 276 opinii", "4.64/4", True),
    ("shop.pl", "99 opinii", "4.9/4", False),
    ("shop.pl", "241 opinii", "3.62/3", False),
    ("shop.pl", "", "", False),
    ("electro.pl", "22 opinie", "4.5/2", True),
    ("Neonet.pl", "2156 opinii", "3.89/4", True),
])
def test_only_the_bigger_shops_count(shop, reviews, rating, expected):
    assert tracker.page_of(page(offer(shop, "10,00", reviews, rating))).offers[0].is_big is expected


def test_offers_of_similar_products_are_left_out():
    similar = '<section class="product-offers product-offers--similar">' + offer("allegro.pl", "5,00") + '</section>'
    assert tracker.page_of(page(rest=similar)).offers == []


def test_an_offer_without_a_shop_or_a_price_is_left_out():
    found = tracker.page_of(page(offer("", "10,00"), offer("x-kom.pl", "zapytaj"),
                                 offer("obi.pl", "inf"), offer("empik.com", "12,00")))
    assert [one.shop for one in found.offers] == ["empik.com"]


@pytest.mark.parametrize("content", [
    b"<html><h1>Are you a robot?</h1></html>",
    page(offer("x-kom.pl", "zapytaj")),
    page(rest='<script type="application/ld+json">{"offers": {"@type": "AggregateOffer"}}</script>'),
    page(offer("x-kom.pl", "10,00"), rest='<div class="show-remaining-offers"></div>'),
])
def test_a_page_that_cannot_be_read_is_refused(content):
    with pytest.raises(ValueError):
        tracker.page_of(content)


@pytest.mark.parametrize("text, expected", [
    ("https://www.ceneo.pl/12345678", product_1),
    ("ceneo.pl/12345678;0280-0.htm", product_1),
    ("Look: https://www.ceneo.pl/12345678?se=abc#tab=click, nice", product_1),
    ("https://m.ceneo.pl/12345678", product_1),
    ("https://www.ceneo.pl/12345678/opinie-2", None),
    ("https://www.ceneo.pl/Smartfony", None),
    ("https://notceneo.pl/12345678", None),
    ("https://example.com/www.ceneo.pl/x", None),
    ("Product 1", None),
])
def test_only_a_link_to_a_product_is_taken(text, expected):
    assert tracker.linked(text) == expected


@pytest.mark.parametrize("price, expected", [(106999, "1069.99 zł"), (99900, "999 zł"), (1050, "10.50 zł")])
def test_a_price_shows_grosze_only_when_there_are_any(price, expected):
    assert tracker.price_text(price) == expected


@pytest.mark.parametrize("shop, expected", [("empik.com", "Empik"), ("Euro.com.pl", "RTV EURO AGD"),
                                            ("idream.pl", "idream"), ("shop.com.pl", "shop"),
                                            ("shop.asus.com", "shop.asus"),
                                            ("81-SPORTS", "81-SPORTS")])
def test_a_shop_is_shown_by_its_name(shop, expected):
    assert tracker.shop_name(shop) == expected


def test_a_shortened_page_is_read_with_the_whole_list(ceneo):
    ceneo.pages[product_1] = shortened_page(offer("x-kom.pl", "10,00"))
    ceneo.lists[rest_url] = whole_list(offer("x-kom.pl", "10,00"), offer("empik.com", "12,00"),
                                       offer("obi.pl", "15,00"))
    found = tracker.read_page(product_1)
    assert found.name == name_1
    assert [one.shop for one in found.offers] == ["x-kom.pl", "empik.com", "obi.pl"]


@pytest.mark.parametrize("content", [None, b"", whole_list(offer("x-kom.pl", "10,00"))])
def test_a_broken_whole_list_is_an_error_and_not_missing_shops(app, bot, ceneo, content):
    follow(app, bot)
    ceneo.pages[product_1] = shortened_page(offer("x-kom.pl", "1 099,00"), offer("empik.com", "1 069,99"))
    if content is not None:
        ceneo.lists[rest_url] = content
    assert [news(app, bot) for _ in range(3)] == [[], [], []]
    assert rows(app, "products")[0]['failed_since'] is not None


# ----- adding -----

def test_the_menu_tells_how_and_offers_to_add(app, bot, ceneo):
    send(app, "/saleseeker")
    assert bot.last.text.startswith("<b>🏷️ Sale seeker:</b>\n\nAdd products from Ceneo")
    assert buttons(bot)[0] == "➕ Add a product"
    assert "📜 My products" not in buttons(bot)


def test_a_product_is_added_by_its_link(app, bot, ceneo):
    follow(app, bot)
    assert ("The product has been added ✅\n\n<b>" + name_1 + "</b>\n"
            "Empik: <i>1069.99 zł</i>\nx-kom: <i>1099 zł</i>") in bot.last.text
    assert ceneo.asked == ["https://www.ceneo.pl/12345678;0280-0.htm"]
    assert ceneo.queries == []
    send(app, "/saleseeker")
    assert "📜 My products" in buttons(bot)


def test_a_product_is_found_by_its_name_and_picked(app, bot, ceneo):
    send(app, "/saleseeker")
    click(app, bot, "add")
    send(app, "product")
    assert ceneo.queries == [("product ceneo.pl", ""), ("product site:ceneo.pl", "")]
    assert buttons(bot)[:2] == [name_1, name_2]
    click(app, bot, "take:" + str(product_2))
    assert name_2 in bot.last.text
    assert [row['product_id'] for row in rows(app, "watchers")] == [product_2]


def test_another_name_can_be_written_under_the_results(app, bot, ceneo):
    send(app, "/saleseeker")
    click(app, bot, "add")
    send(app, "product")
    ceneo.results = ceneo.results[1:]
    send(app, "product 2")
    assert buttons(bot)[0] == name_2


def test_nothing_found_asks_again(app, bot, ceneo):
    ceneo.results = []
    send(app, "/saleseeker")
    click(app, bot, "add")
    send(app, "nothing like this")
    assert "I have not found such a product" in bot.last.text
    assert "Write the name of a product" in bot.last.text
    send(app, "https://www.ceneo.pl/999")
    assert "I have not found such a product" in bot.last.text
    assert rows(app, "products") == []


def test_a_name_too_long_is_refused(app, bot, ceneo):
    send(app, "/saleseeker")
    click(app, bot, "add")
    send(app, "x" * 151)
    assert "150" in bot.last.text
    assert ceneo.queries == []


def test_a_silent_ceneo_says_so(app, bot, ceneo):
    ceneo.is_down = True
    follow(app, bot)
    assert "The prices cannot be checked now" in bot.last.text
    send(app, "product")
    assert "The prices cannot be checked now" in bot.last.text


def test_the_search_uses_the_key_only_when_refused_without_it(app, ceneo, monkeypatch):
    monkeypatch.setattr(Ctx, "has_token", lambda self, name: True)
    monkeypatch.setattr(Ctx, "token", lambda self, name: "key")
    ceneo.statuses = [429]
    tracker.searched(context(app), "product")
    assert [key for _, key in ceneo.queries] == ["", "key", ""]


def test_a_refused_second_search_keeps_what_was_found(app, ceneo):
    ceneo.statuses = [200, 429]
    assert [name for _, name in tracker.searched(context(app), "product")] == [name_1, name_2]
    ceneo.statuses = [429]
    with pytest.raises(requests.HTTPError):
        tracker.searched(context(app), "product")


def test_ceneo_is_asked_without_following_it_elsewhere(monkeypatch):
    asked = []
    monkeypatch.setattr("requests.get", lambda url, **options: asked.append(options) or Answer())
    tracker.http_get(tracker.product_url)
    assert asked[0]['allow_redirects'] is False and asked[0]['timeout'] == tracker.timeouts


def test_the_log_does_not_tell_which_product(app, bot, ceneo, capsys):
    follow(app, bot)
    click(app, bot, "remove_confirmed:" + str(product_1))
    ceneo.is_down = True
    follow(app, bot)
    logged = printed(capsys)
    assert "Product added" in logged and "Product deleted" in logged and "Could not look for a product" in logged
    assert str(product_1) not in "".join(line for line in logged.split("\n") if "roduct" in line)


def test_the_same_product_is_not_added_twice(app, bot, ceneo):
    follow(app, bot)
    follow(app, bot)
    assert "already on your list" in bot.last.text
    assert len(rows(app, "watchers")) == 1


def test_the_list_has_a_limit(app, bot, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "product_limit", 1)
    follow(app, bot)
    send(app, "/saleseeker")
    click(app, bot, "add")
    assert "You already have 1 products" in bot.last.text
    click(app, bot, "take:" + str(product_2))
    assert "You already have 1 products" in bot.last.text
    assert len(rows(app, "watchers")) == 1


def test_products_added_at_once_stay_within_the_limit(app, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "product_limit", 1)
    tracker.watch(context(app), product_1)
    with pytest.raises(tracker.Full):
        tracker.watch(context(app), product_2)
    assert "You already have 1 products" in tracker.added(context(app), product_2)
    assert [row['id'] for row in rows(app, "products")] == [product_1]


def test_the_limit_holds_when_two_products_are_added_in_the_same_moment(app, bot, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "product_limit", 1)
    both = threading.Barrier(2)
    read = tracker.read_page

    def together(wanted: int):
        found = read(wanted)
        both.wait(5)
        return found

    monkeypatch.setattr(tracker, "read_page", together)
    for product in (product_1, product_2):
        app.router.handle_callback(make_callback("saleseeker:take:" + str(product)))
    app.router.wait_for_tasks()
    assert len(rows(app, "watchers")) == len(rows(app, "products")) == 1
    assert any("You already have 1 products" in message.text for message in bot.shown)


def test_a_check_does_not_forget_a_product_being_added(app, bot, ceneo, monkeypatch):
    store, checks = tracker.store, []

    def slow(*arguments):
        if not checks:
            checks.append(threading.Thread(target=check, args=(app,)))
            checks[0].start()
            checks[0].join(0.2)
        return store(*arguments)

    with monkeypatch.context() as slowly:
        slowly.setattr(tracker, "store", slow)
        follow(app, bot)
    checks[0].join()
    assert "The product has been added" in bot.last.text and len(rows(app, "watchers")) == 1


def test_a_product_not_read_for_long_is_read_when_added(app, bot, ceneo):
    follow(app, bot, user_id=2)
    app.storage.access.allow(2, "saleseeker", False)
    app.storage.database.execute("UPDATE module_saleseeker_products SET checked_at = '2026-01-01T10:00:00';")
    ceneo.pages[product_1] = page(offer("x-kom.pl", "500,00"))
    follow(app, bot)
    assert "500 zł" in bot.last.text and rows(app, "products")[0]['checked_at'] > "2026-01-02"


def test_two_people_share_one_product(app, bot, ceneo):
    follow(app, bot)
    follow(app, bot, user_id=2)
    assert len(ceneo.asked) == 1
    assert len(rows(app, "products")) == 1
    assert len(rows(app, "watchers")) == 2


def test_a_product_without_bigger_shops_can_be_added(app, bot, ceneo):
    ceneo.pages[product_1] = page(offer("tiny", "900,00", "3 opinie"))
    follow(app, bot)
    assert "None of the bigger shops sells it now" in bot.last.text
    assert "tiny" not in bot.last.text


# ----- products -----

def test_a_product_shows_its_prices_from_the_cheapest(app, bot, ceneo):
    follow(app, bot)
    send(app, "/saleseeker")
    click(app, bot, "products")
    assert buttons(bot)[0] == "1069.99 zł - " + name_1
    click(app, bot, "one:" + str(product_1))
    assert bot.last.text.index("Empik") < bot.last.text.index("x-kom")
    assert "Lowest so far: <i>1069.99 zł (" in bot.last.text
    assert buttons(bot)[:3] == ["📈 Chart", "🔗 Open on Ceneo", "🗑️ Delete"]


def test_the_list_is_paged(app, bot, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "page_size", 1)
    follow(app, bot)
    follow(app, bot, product_2)
    send(app, "/saleseeker")
    click(app, bot, "products")
    first = buttons(bot)[0]
    assert "➡️ Next" in buttons(bot)
    click(app, bot, "products:1")
    assert buttons(bot)[0] != first


def test_deleting_asks_first(app, bot, ceneo):
    follow(app, bot)
    click(app, bot, "remove:" + str(product_1))
    assert "Do you really want to delete this product?" in bot.last.text
    assert len(rows(app, "watchers")) == 1
    click(app, bot, "remove_confirmed:" + str(product_1))
    assert bot.last.text.endswith("The product has been deleted ✅")


def test_a_product_stays_until_the_last_person_leaves(app, bot, ceneo):
    follow(app, bot)
    follow(app, bot, user_id=2)
    click(app, bot, "remove_confirmed:" + str(product_1))
    assert len(rows(app, "products")) == 1
    click(app, bot, "remove_confirmed:" + str(product_1), user_id=2)
    assert [rows(app, name) for name in ("products", "watchers", "offers", "prices")] == [[], [], [], []]


def test_a_product_of_a_deleted_person_is_forgotten(app, bot, ceneo):
    follow(app, bot)
    app.storage.database.execute("DELETE FROM users WHERE id = 1;")
    check(app)
    assert rows(app, "products") == []
    assert len(ceneo.asked) == 1


@pytest.mark.parametrize("action", ["one", "remove", "remove_confirmed", "chart"])
def test_a_product_of_somebody_else_is_out_of_reach(app, bot, ceneo, action):
    follow(app, bot)
    click(app, bot, action + ":" + str(product_1), user_id=2)
    assert bot.last.text.endswith("This product is no longer on your list 💔")
    assert len(rows(app, "watchers")) == 1


# ----- checking -----

def test_every_change_comes_in_one_message(app, bot, ceneo):
    follow(app, bot)
    follow(app, bot, product_2)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 100,00"),
                                  offer("morele.net", "950,00"), offer("tiny", "1,00", "3 opinie"))
    ceneo.pages[product_2] = page(offer("x-kom.pl", "1 198,00"), name=name_2)
    sent = news(app, bot)
    assert len(sent) == 1
    assert sent[0].startswith("🏷️ <b>Sale seeker:</b>\n\n")
    assert ("<b>" + name_1 + "</b>\n🆕 Morele: <i>950 zł</i> (new on Ceneo)\n"
            "⬇️ x-kom: <i>999 zł</i> (was 1099 zł)\n⬆️ Empik: <i>1100 zł</i> (was 1069.99 zł)") in sent[0]
    assert "⬇️ x-kom: <i>1198 zł</i> (was 1199 zł)" in sent[0]
    assert "tiny" not in sent[0]
    assert news(app, bot) == []


def test_each_person_hears_in_their_language_about_their_products_only(app, bot, ceneo):
    follow(app, bot)
    follow(app, bot, product_2, user_id=2)
    app.storage.settings.set_language(2, "pl")
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))
    ceneo.pages[product_2] = page(offer("x-kom.pl", "1 198,00"), name=name_2)
    bot.clear()
    check(app)
    told = {message.chat_id: message.text for message in bot.sent}
    assert name_1 in told[1] and name_2 not in told[1]
    assert name_2 in told[2] and "(było 1199 zł)" in told[2]


def test_news_that_did_not_arrive_come_with_the_next_check(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))
    with monkeypatch.context() as broken:
        broken.setattr(JobCtx, "send", lambda self, user_id, view: False)
        assert news(app, bot) == []
    assert "⬇️ x-kom: <i>999 zł</i> (was 1099 zł)" in news(app, bot)[0]
    assert news(app, bot) == [] and rows(app, "news") == []


def test_news_are_not_lost_when_a_check_breaks_off(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))

    def broken(*_):
        raise RuntimeError("stopped")

    with monkeypatch.context() as stopped:
        stopped.setattr(tracker, "keep", broken)
        with pytest.raises(RuntimeError):
            check(app)
    assert "⬇️ x-kom: <i>999 zł</i> (was 1099 zł)" in news(app, bot)[0]


def test_news_arrive_in_the_order_they_came(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    follow(app, bot, product_2, user_id=2)
    ceneo.pages[product_2] = page(offer("x-kom.pl", "1 198,00"), name=name_2)
    send_now, tries = JobCtx.send, []

    def second_time(self, user_id, view):
        tries.append(user_id)
        return tries.count(1) > 2 and send_now(self, user_id, view) if user_id == 1 else send_now(self, user_id, view)

    monkeypatch.setattr(JobCtx, "send", second_time)
    bot.clear()
    for price in ("999,00", "1 500,00", "1 500,00"):
        ceneo.pages[product_1] = page(offer("x-kom.pl", price), offer("empik.com", "1 069,99"))
        check(app)
    assert tries == [1, 2, 1, 1, 1]
    told = [message.text for message in bot.sent if message.chat_id == 1]
    assert "999 zł" in told[0] and "1500 zł" in told[1] and len(told) == 2


def test_a_page_read_before_the_product_was_added_again_is_passed_over(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    late = (datetime.now() + timedelta(minutes=1)).isoformat(timespec="seconds")
    read = tracker.read_page

    def slow(product: int):
        found = read(product)
        app.storage.database.execute("UPDATE module_saleseeker_products SET checked_at = ?;", (late,))
        return found

    monkeypatch.setattr(tracker, "read_page", slow)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "500,00"))
    assert news(app, bot) == [] and rows(app, "products")[0]['checked_at'] == late


def test_news_that_cannot_arrive_are_dropped_after_a_day(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))
    with monkeypatch.context() as broken:
        broken.setattr(JobCtx, "send", lambda self, user_id, view: False)
        check(app)
    app.storage.database.execute("UPDATE module_saleseeker_news SET created_at = '2026-01-01T10:00:00';")
    assert news(app, bot) == [] and rows(app, "news") == []


@pytest.mark.parametrize("is_banned", [True, False])
def test_a_person_without_access_hears_nothing(app, bot, ceneo, is_banned):
    follow(app, bot)
    follow(app, bot, user_id=2)
    follow(app, bot, product_2, user_id=2)
    if is_banned:
        app.storage.users.set_role(2, Role.BANNED)
    else:
        app.storage.access.allow(2, "saleseeker", False)
    ceneo.asked.clear()
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))
    bot.clear()
    check(app)
    assert [message.chat_id for message in bot.sent] == [1]
    assert len(ceneo.asked) == 1 and rows(app, "news") == []


def test_names_are_escaped_in_the_news(app, bot, ceneo):
    ceneo.pages[product_1] = page(offer("x-kom.pl", "1 099,00"), name="A &lt;b&gt; &amp; C")
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), name="A &lt;b&gt; &amp; C")
    assert "<b>A &lt;b&gt; &amp; C</b>" in news(app, bot)[0]


def test_a_shop_missed_once_is_not_shown(app, bot, ceneo):
    follow(app, bot)
    app.storage.database.execute("UPDATE module_saleseeker_products SET checked_at = '2026-01-01T10:00:00';")
    app.storage.database.execute("UPDATE module_saleseeker_offers SET seen_at = '2026-01-01T10:00:00';")
    ceneo.pages[product_1] = page(offer("x-kom.pl", "1 099,00"))
    check(app)
    assert [row['shop'] for row in tracker.offers_of(context(app), product_1)] == ["x-kom.pl"]


def test_a_shop_is_gone_only_after_two_checks(app, bot, ceneo):
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "1 099,00"))
    assert news(app, bot) == []
    assert "💔 Empik: <i>gone from Ceneo</i>" in news(app, bot)[0]
    assert news(app, bot) == []
    ceneo.pages[product_1] = page(offer("x-kom.pl", "1 099,00"), offer("empik.com", "1 000,00"))
    assert "🆕 Empik: <i>1000 zł</i> (new on Ceneo)" in news(app, bot)[0]


def test_a_shop_back_after_one_check_is_not_gone(app, bot, ceneo):
    follow(app, bot)
    both, one = ceneo.pages[product_1], page(offer("x-kom.pl", "1 099,00"))
    for shown in (one, both, one, both):
        ceneo.pages[product_1] = shown
        assert news(app, bot) == []


def test_a_shop_already_tracked_stays_when_its_rating_falls(app, bot, ceneo):
    ceneo.pages[product_1] = page(offer("shop.pl", "100,00", "100 opinii"))
    follow(app, bot)
    ceneo.pages[product_1] = page(offer("shop.pl", "90,00", "99 opinii"))
    assert "⬇️ shop: <i>90 zł</i> (was 100 zł)" in news(app, bot)[0]


def test_a_product_read_a_moment_ago_waits(app, bot, ceneo, monkeypatch):
    follow(app, bot)
    monkeypatch.setattr(tracker, "recent", timedelta(minutes=30))
    check(app)
    assert len(ceneo.asked) == 1


def test_an_error_is_told_once_after_a_day_and_once_when_it_is_over(app, bot, ceneo):
    follow(app, bot)
    ceneo.is_down = True
    assert news(app, bot) == []
    age(app, 23)
    assert news(app, bot) == []
    age(app, 24)
    sent = news(app, bot)
    assert len(sent) == 1
    assert "I have not been able to read the prices of these products for a day 💔\n<b>" + name_1 in sent[0]
    assert news(app, bot) == []
    ceneo.is_down = False
    ceneo.pages[product_1] = page(offer("x-kom.pl", "1 000,00"), offer("empik.com", "1 069,99"))
    sent = news(app, bot)
    assert "⬇️ x-kom: <i>1000 zł</i> (was 1099 zł)" in sent[0]
    assert "I can read the prices of these products again ✅\n<b>" + name_1 in sent[0]
    assert news(app, bot) == []


def test_a_short_error_is_never_told(app, bot, ceneo):
    follow(app, bot)
    ceneo.is_down = True
    check(app)
    ceneo.is_down = False
    assert news(app, bot) == []
    assert rows(app, "products")[0]['failed_since'] is None


def test_a_refusing_ceneo_is_left_alone(app, bot, ceneo, monkeypatch):
    for product in range(1, 6):
        ceneo.pages[product] = page(offer("x-kom.pl", "10,00"), name="Product " + str(product))
        follow(app, bot, product)
    ceneo.asked.clear()
    ceneo.is_down = True
    check(app)
    assert len(ceneo.asked) == tracker.refused_in_a_row
    assert all(row['failed_since'] for row in rows(app, "products"))


def test_products_that_failed_before_get_their_turn(app, bot, ceneo, monkeypatch):
    for product in range(1, 9):
        ceneo.pages[product] = page(offer("x-kom.pl", "10,00"), name="Product " + str(product))
        follow(app, bot, product)
    answer, seen = ceneo.get, set()

    def only_some(url: str) -> Answer:
        found = answer(url)
        if len(ceneo.asked) > 4:
            return Answer(status=429)
        seen.add(url)
        return found

    monkeypatch.setattr(tracker, "http_get", only_some)
    for _ in range(60):
        ceneo.asked.clear()
        check(app)
    assert len(seen) == 8


def test_a_vanished_product_does_not_stop_the_others(app, bot, ceneo):
    for product in range(1, 6):
        ceneo.pages[product] = page(offer("x-kom.pl", "10,00"), name="Product " + str(product))
        follow(app, bot, product)
    for product in range(1, 5):
        del ceneo.pages[product]
    ceneo.pages[5] = page(offer("x-kom.pl", "9,00"), name="Product 5")
    ceneo.asked.clear()
    assert "Product 5" in news(app, bot)[0]
    assert len(ceneo.asked) == 5


def test_only_refusals_in_a_row_stop_a_check(app, bot, ceneo, monkeypatch):
    for product in range(1, 8):
        ceneo.pages[product] = page(offer("x-kom.pl", "10,00"), name="Product " + str(product))
        follow(app, bot, product)
    ceneo.asked.clear()
    answer = ceneo.get

    def every_third(url: str) -> Answer:
        found = answer(url)
        return found if len(ceneo.asked) % 3 == 0 else Answer(status=503)

    monkeypatch.setattr(tracker, "http_get", every_third)
    check(app)
    assert len(ceneo.asked) == 7


def test_a_long_list_of_shops_is_cut(app, bot, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "shown_shops", 1)
    follow(app, bot)
    assert "Empik: <i>1069.99 zł</i>\n…\n" in bot.last.text
    assert "x-kom" not in bot.last.text


def test_news_of_one_product_are_split_too(monkeypatch):
    monkeypatch.setattr(tracker, "message_size", 10)
    assert tracker.messages_of(["12345\n123\n12345678", "1"]) == ["12345\n123", "12345678\n\n1"]


def test_long_news_are_split(app, bot, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "message_size", 100)
    follow(app, bot)
    follow(app, bot, product_2)
    ceneo.pages[product_1] = page(offer("x-kom.pl", "999,00"), offer("empik.com", "1 069,99"))
    ceneo.pages[product_2] = page(offer("x-kom.pl", "1 198,00"), name=name_2)
    assert len(news(app, bot)) == 2


# ----- the chart -----

def test_the_chart_follows_the_lowest_price_and_its_shop(app, bot, ceneo):
    moments = iter("2099-12-12T1" + str(hour) + ":00:00" for hour in range(10))
    follow(app, bot)
    ctx = context(app)
    both = [offer("x-kom.pl", "900,00"), offer("empik.com", "900,00")]
    for offers in ([offer("x-kom.pl", "900,00")], both, [offer("x-kom.pl", "950,00"), both[1]], [], []):
        tracker.store(ctx, product_1, tracker.page_of(page(*offers)), next(moments))
    assert [(low.price, low.shop) for low in tracker.lowest_over_time(ctx, product_1)] == [
        (106999, "empik.com"), (90000, "x-kom.pl"), (90000, "empik.com"), (None, "")]
    click(app, bot, "chart:" + str(product_1))
    assert not_none(bot.last.photo).startswith(b"\x89PNG")
    assert "The lowest price over time and the shop that had it" in bot.last.text
    assert "2099-12-12 10:00 - 900 zł (x-kom)\n2099-12-12 12:00 - 900 zł (Empik)" in bot.last.text


def test_the_shops_that_were_the_cheapest_for_longest_get_the_colors():
    lows = [tracker.Low("2026-12-%02dT10:00:00" % day, "shop" + str(day), day * 100) for day in range(1, 8)]
    lows.append(tracker.Low("2026-12-08T10:00:00", "shop7", 100))
    colors = tracker.colors_of(tracker.steps_of(lows, "2026-12-20T10:00:00"))
    assert len(colors) == len(tracker.line_colors) == len(set(colors.values()))
    assert colors["shop7"] == tracker.line_colors[0]
    assert "shop6" not in colors


def test_a_chart_of_one_moment_has_room_around_it(monkeypatch):
    seen = []
    monkeypatch.setattr(Figure, "savefig", lambda figure, *_, **__: seen.append(figure.axes[0].get_xlim()))
    moment = datetime(2026, 12, 9, 12)
    tracker.draw([tracker.Step(moment, moment, "x-kom.pl", 109900)], "Product 1", "Other")
    assert 1 / 24 < seen[0][1] - seen[0][0] < 1 / 4


def test_a_chart_without_prices_says_so(app, bot, ceneo):
    ceneo.pages[product_1] = page()
    follow(app, bot)
    click(app, bot, "chart:" + str(product_1))
    assert "None of the bigger shops sells it now" in bot.last.text
    assert bot.last.photo is None


# ----- the assistant -----

def test_the_assistant_finds_adds_lists_and_deletes(app, ceneo):
    ctx = context(app)
    assert tracker.act_find(ctx, "product").result == [{'product_id': product_1, 'name': name_1},
                                                       {'product_id': product_2, 'name': name_2}]
    assert tracker.act_find(ctx, "https://www.ceneo.pl/12345678").result == [{'product_id': product_1, 'name': name_1}]
    outcome = tracker.act_add(ctx, product_1)
    assert outcome.status == "asking" and name_1 in str(outcome.result)
    assert rows(app, "watchers") == []
    assert "The product has been added" in not_none(outcome.then)()
    listed = tracker.act_list(ctx).result
    assert isinstance(listed, list)
    assert listed[0]['prices_pln'] == {'Empik': 1069.99, 'x-kom': 1099.0}
    assert listed[0]['lowest_so_far_pln'] == 1069.99
    assert tracker.act_add(ctx, product_1).status == "refused"
    assert tracker.act_delete(context(app, 2), product_1).status == "refused"
    assert "deleted" in not_none(tracker.act_delete(ctx, product_1).then)()
    assert rows(app, "products") == []


def test_the_assistant_changes_nothing_without_a_confirmation(app):
    confirmed = {action.name for action in not_none(app.registry.get("saleseeker")).actions if action.is_confirmed}
    assert confirmed == {"add", "delete"}


def test_the_assistant_gets_the_lower_price_of_two_shops_of_one_name(app, ceneo, monkeypatch):
    monkeypatch.setattr(tracker, "told_shops", 3)
    ceneo.pages[product_1] = page(offer("ikea.com", "150,00"), offer("ikea.pl", "100,00"), offer("obi.pl", "120,00"),
                                  offer("empik.com", "200,00"))
    ctx = context(app)
    tracker.watch(ctx, product_1)
    listed = tracker.act_list(ctx).result
    assert isinstance(listed, list) and listed[0]['prices_pln'] == {'IKEA': 100.0, 'OBI': 120.0}


def test_the_assistant_hears_why_not(app, ceneo, monkeypatch):
    ctx = context(app)
    assert "no such product" in str(tracker.act_add(ctx, 999).result)
    ceneo.is_down = True
    assert "cannot be checked" in str(tracker.act_add(ctx, product_1).result)
    assert "cannot be checked" in str(tracker.act_find(ctx, "product").result)
    monkeypatch.setattr(tracker, "product_limit", 0)
    assert "You already have 0 products" in str(tracker.act_add(ctx, product_1).result)


def test_the_assistant_knows_the_tracked_products(app, bot, ceneo):
    assert tracker.summary(context(app)) == ""
    follow(app, bot)
    assert tracker.summary(context(app)) == "Tracked products:\n1069.99 zł - " + name_1
