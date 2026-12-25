"""Тесты запуска 10 (В2): контакты в постах, коды CQG и брендирование картинок."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from quality_fixtures import (
    PLAN_TK,
    facts_tk,
    facts_zh,
    plan_row,
    valid_post_tk,
    valid_post_zh,
)

from rag_assistant.content import free_slots
from rag_assistant.content.branding import (
    BRAND_POST_WIDTH_RATIO,
    POST_MARGIN_RATIO,
    STORY_MAX_WIDTH_RATIO,
    STORY_ZONE_BOTTOM,
    STORY_ZONE_TOP,
    apply_brand,
    brand_for_location,
    template_is_branded,
    usable_logo,
)
from rag_assistant.content.contacts import (
    append_contact_block,
    contact_block,
    contacts_from_profile,
    format_phone,
    get_contacts,
    phone_key,
    prepare_for_send,
    profile_lines,
    strip_foreign_contacts,
    visible_length,
    visible_text,
)
from rag_assistant.content.facts import Facts
from rag_assistant.content.quality_gate import validate_post_draft
from rag_assistant.content.story import (
    SHORT_DISCLAIMER,
    STORY_CAPTION_LIMIT,
    StoryText,
    generate_story_text,
    render_story_image,
)

TODAY = date(2026, 12, 1)


def _utf16_slice(text: str, offset: int, length: int) -> str:
    """Срез текста по единицам UTF-16 — так сущности понимает Bot API."""
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode("utf-16-le")

TK_PROFILE = {
    "location_id": "TK",
    "address": "Москва, ул. Менжинского, 27",
    "phone": "+7 (985) 333-08-69",
    "telegram": "@tochkamenzhinskogo",
    "booking_url": "https://n1411846.yclients.ru",
}
ZH_PROFILE = {
    "location_id": "ZH_L",
    "address": "рядом с Серпуховом, за рекой",
    "phone": "+7 (900) 000-00-00",
    "telegram": "@zhidkiy_hleb",
    "booking_url": "",
}
NEW_LOCATION_PROFILE = {
    "location_id": "TK_BL",
    "address": "Москва, ул. Миклухо-Маклая, 18к3",
    "phone": "+7 (916) 791-25-09",
    "telegram": "@Tochka_belyevo",
    "booking_url": "https://n85513.yclients.ru",
}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Изоляция от .env: настройки задаём только через monkeypatch."""
    monkeypatch.setenv("ALCOHOL_POLICY", "")
    monkeypatch.delenv("VALIDATION_REPORTS_DIR", raising=False)
    monkeypatch.delenv("JUDGE_MODEL", raising=False)


def _contacts(profile=None):
    return contacts_from_profile("TK", profile or TK_PROFILE)
class TestContacts:
    """Пункт 1–2: контакты из таблицы и контактный блок поста."""

    def test_contacts_from_table_profile(self):
        contacts = _contacts()
        assert contacts.address == TK_PROFILE["address"]
        assert contacts.phone == TK_PROFILE["phone"]
        assert contacts.telegram == "@tochkamenzhinskogo"
        assert contacts.booking_url == "https://n1411846.yclients.ru"
        assert contacts.name == "Точка Красоты, Менжинского 27"

    def test_empty_profile_fields_are_none(self):
        contacts = contacts_from_profile("ZH_L", ZH_PROFILE)
        assert contacts.booking_url is None
        empty = contacts_from_profile("TK", {})
        assert empty.phone is None
        assert empty.telegram is None
        assert empty.booking_url is None
        assert empty.address is None

    def test_get_contacts_reads_profile_via_facts(self):
        facts = facts_tk()
        contacts = get_contacts("TK", facts=facts)
        assert contacts.phone == TK_PROFILE["phone"]
        assert contacts.telegram == "@tochkamenzhinskogo"

    def test_get_contacts_uses_collect_profile(self, monkeypatch):
        calls = []

        def fake_collect_profile(location_id, *, collection=None, limit=400):
            calls.append(location_id)
            return dict(TK_PROFILE)

        monkeypatch.setattr(
            "rag_assistant.content.contacts.collect_profile", fake_collect_profile
        )
        contacts = get_contacts("TK_BL")
        assert calls == ["TK_BL"]
        assert contacts.phone == TK_PROFILE["phone"]

    def test_telegram_from_link_becomes_username(self):
        contacts = contacts_from_profile(
            "TK", {**TK_PROFILE, "telegram": "https://t.me/Tochka_M"}
        )
        assert contacts.telegram == "@Tochka_M"

    def test_block_has_address_phone_telegram_and_booking(self):
        block = contact_block(_contacts())
        lines = block.splitlines()
        assert lines[0].startswith("📍 Точка Красоты, Менжинского 27")
        assert lines[1] == "📞 +7 (985) 333-08-69"
        assert lines[2] == "Telegram: @tochkamenzhinskogo"
        assert lines[3] == "Запишись: https://n1411846.yclients.ru"
        # Адрес не дублируется, если он уже в каноническом названии.
        assert block.count("Менжинского") == 1

    def test_zh_has_no_booking_line_without_url(self):
        contacts = contacts_from_profile("ZH_L", ZH_PROFILE)
        block = contact_block(contacts)
        assert "📍 Жидкий хлеб, рядом с Серпуховом, за рекой" in block
        assert "📞 +7 (900) 000-00-00" in block
        assert "Telegram: @zhidkiy_hleb" in block
        assert "Запишись" not in block

    def test_new_location_gets_own_address_and_contacts(self):
        contacts = contacts_from_profile("TK_BL", NEW_LOCATION_PROFILE)
        block = contact_block(contacts)
        assert block.startswith("📍 Точка Красоты, Миклухо-Маклая 18к3")
        assert "📞 +7 (916) 791-25-09" in block
        assert "Telegram: @Tochka_belyevo" in block
        assert "https://n85513.yclients.ru" in block
        assert "Менжинского" not in block

    def test_empty_phone_line_skipped(self):
        contacts = contacts_from_profile("TK", {**TK_PROFILE, "phone": ""})
        block = contact_block(contacts)
        assert "📞" not in block
        assert "Telegram: @tochkamenzhinskogo" in block

    def test_post_block_inserted_before_hashtags_and_18_plus(self):
        text = "Зимний уход за волосами.\n\n#БьютиМенжинского #Уход\n\n18+"
        updated, added = append_contact_block(text, _contacts())
        assert added is True
        lines = updated.splitlines()
        assert lines[-1] == "18+"
        hashtags_index = lines.index("#БьютиМенжинского #Уход")
        booking_index = next(
            i for i, line in enumerate(lines) if line.startswith("Запишись:")
        )
        assert booking_index < hashtags_index
        assert lines.count("📞 +7 (985) 333-08-69") == 1

    def test_active_link_entities_for_send(self):
        updated, _added = append_contact_block("Текст поста.", _contacts())
        sent, entities = prepare_for_send(updated)
        assert "https://n1411846.yclients.ru" not in sent
        assert len(entities) == 1
        entity = entities[0]
        assert entity["type"] == "text_link"
        assert entity["url"] == "https://n1411846.yclients.ru"
        # Bot API считает offset в единицах UTF-16: 📍 и 📞 — по две единицы.
        visible = _utf16_slice(sent, entity["offset"], entity["length"])
        assert visible == "Запишись"
        assert "Текст поста." in sent
        assert "📞 +7 (985) 333-08-69" in sent

    def test_foreign_contacts_removed(self):
        text = (
            "Звоните +7 (999) 123-45-67, пишите @foreign_manager "
            "и заходите на https://spam.example. "
            "Или пишите @tochkamenzhinskogo, звоните +7 (985) 333-08-69."
        )
        cleaned, fixes = strip_foreign_contacts(text, _contacts())
        assert "+7 (999) 123-45-67" not in cleaned
        assert "@foreign_manager" not in cleaned
        assert "https://spam.example" not in cleaned
        assert "@tochkamenzhinskogo" in cleaned
        assert "+7 (985) 333-08-69" in cleaned
        assert fixes

    def test_append_does_not_duplicate_on_regenerate(self):
        text = "Текст поста."
        once, added = append_contact_block(text, _contacts())
        assert added is True
        twice, added_again = append_contact_block(once, _contacts())
        assert added_again is False
        assert twice == once
        # Смена формата: текст уже с блоком — второй раз не добавляем.
        formatted, added_third = append_contact_block(
            f"Формат: сторис\n\n{once}", _contacts()
        )
        assert added_third is False
        assert formatted.count("📞 +7 (985) 333-08-69") == 1

    def test_free_slots_profile_lines_not_duplicated(self):
        facts = facts_tk()
        text = (
            "Свободные окошки на 20.12.\n\n"
            "Карина: 18:50–22:00\n\n"
            + "\n".join(profile_lines(facts))
        )
        assert free_slots._profile_lines(facts) == profile_lines(facts)
        updated, added = append_contact_block(text, get_contacts("TK", facts=facts))
        assert added is False
        assert updated == text

    def test_limit_shrinks_body_not_block(self):
        body = "\n\n".join(
            ["Первый абзац про уход за волосами. " * 10]
            + ["Дополнительный абзац текста. " * 10 for _ in range(5)]
        )
        updated, added = append_contact_block(body, _contacts(), limit=400)
        assert added is True
        assert contact_block(_contacts()) in updated
        # Лимит считается по видимому тексту: URL за «Запишись» уйдёт в сущность.
        assert visible_length(updated) <= 400
        assert updated.startswith("Первый абзац")

    def test_no_contacts_anywhere_no_warning(self):
        facts = Facts(location_id="TK", profile={"address": "Адрес"})
        report = validate_post_draft(
            valid_post_tk(),
            facts=facts,
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        codes = {issue.code for issue in report.issues}
        assert "missing_contacts" not in codes
        assert "foreign_contact" not in codes

    def test_cgq_warning_missing_contacts(self):
        report = validate_post_draft(
            valid_post_tk(),
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        issues = [issue for issue in report.issues if issue.code == "missing_contacts"]
        assert issues
        assert issues[0].severity == "warning"
        assert not any(
            issue.code == "missing_contacts" and issue.severity == "error"
            for issue in report.issues
        )

    def test_cgq_no_warning_when_block_added(self):
        draft = valid_post_tk()
        updated, added = append_contact_block(
            draft.text, contacts_from_profile("TK", facts_tk().profile)
        )
        assert added is True
        report = validate_post_draft(
            replace(draft, text=updated),
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        codes = {issue.code for issue in report.issues}
        assert "missing_contacts" not in codes

    def test_cgq_error_foreign_contact(self):
        draft = replace(
            valid_post_tk(),
            text=valid_post_tk().text
            + " Пишите @foreign_boss, звоните +7 (999) 123-45-67,"
            " запись на https://evil.example. Запишись",
        )
        report = validate_post_draft(
            draft,
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        foreign = [issue for issue in report.issues if issue.code == "foreign_contact"]
        assert foreign
        assert {issue.severity for issue in foreign} == {"error"}
        assert report.decision == "rejected"

    def test_cgq_word_zapishi_without_link_is_not_contact(self):
        draft = replace(valid_post_tk(), text=valid_post_tk().text + " Запишись")
        report = validate_post_draft(
            draft,
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        codes = {issue.code for issue in report.issues}
        assert "foreign_contact" not in codes

    def test_cgq_check_is_opt_in_for_old_drafts(self):
        report = validate_post_draft(
            valid_post_tk(),
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
        )
        codes = {issue.code for issue in report.issues}
        assert "missing_contacts" not in codes

    def test_check_mode_does_not_append_contacts(self):
        assistant = _assistant()
        text = (
            "Зимой волосы требуют бережного внимания. Мастер подберёт "
            "подходящий вариант. Запишитесь через онлайн-запись салона."
        )
        reply = assistant._finalize("check", "TK", text, facts_tk(), False)
        assert "📞" not in reply.text
        assert "📍" not in reply.text
        assert reply.text == text

    def test_quick_mode_appends_contacts(self):
        assistant = _assistant()
        text = (
            "Зимой волосы требуют бережного внимания. Мастер подберёт "
            "подходящий вариант. Запишитесь через онлайн-запись салона."
        )
        reply = assistant._finalize("quick", "TK", text, facts_tk(), False)
        assert "📍 Точка Красоты, Менжинского 27" in reply.text
        assert "📞 +7 (985) 333-08-69" in reply.text
        assert "Telegram: @tochkamenzhinskogo" in reply.text
        assert "Запишись: https://n1411846.yclients.ru" in reply.text


def _assistant():
    from rag_assistant.content.assistant import ContentAssistant

    class _Cache:
        def get(self, question, *, namespace):
            return None

        def put(self, question, answer, *, namespace):
            return None

    class _Registry:
        def is_empty(self):
            return False

    return ContentAssistant(
        cache=_Cache(), chat=lambda s, u, t: "ok", registry=_Registry()
    )


class TestBranding:
    """Пункт 5: бренд на копии картинки, оригинал не меняется."""

    def _image(self, tmp_path, name="post.png", size=(1000, 1000)):
        from PIL import Image

        path = tmp_path / name
        Image.new("RGB", size, (200, 200, 200)).save(path)
        return path

    def _diff_box(self, before, after):
        from PIL import Image, ImageChops

        with Image.open(before) as first, Image.open(after) as second:
            diff = ImageChops.difference(
                first.convert("RGB"), second.convert("RGB")
            )
            return diff.getbbox()

    def test_tk_logo_readable_with_alpha(self):
        brand = brand_for_location("TK")
        assert brand is not None
        assert brand.logo is not None
        assert usable_logo(brand.logo)

    def test_zh_uses_text_plate_without_logo_file(self):
        brand = brand_for_location("ZH_L")
        assert brand is not None
        assert brand.name == "Жидкий хлеб"
        assert brand.logo is None

    def test_post_brand_copy_top_right(self, tmp_path):
        source = self._image(tmp_path)
        original = source.read_bytes()
        result = apply_brand(source, "TK", kind="post")
        assert result is not None
        assert result.method == "logo"
        assert result.path != source
        assert source.read_bytes() == original
        box = self._diff_box(source, result.path)
        width = box[2] - box[0]
        margin = int(1000 * POST_MARGIN_RATIO)
        assert width <= int(1000 * BRAND_POST_WIDTH_RATIO)
        assert abs(1000 - box[2] - margin) <= 2
        assert abs(box[1] - margin) <= 2

    def test_zh_post_plate_top_right(self, tmp_path):
        source = self._image(tmp_path)
        result = apply_brand(source, "ZH_L", kind="post")
        assert result is not None
        assert result.method == "plate"
        box = self._diff_box(source, result.path)
        width = box[2] - box[0]
        assert width <= int(1000 * BRAND_POST_WIDTH_RATIO)
        assert abs(1000 - box[2] - int(1000 * POST_MARGIN_RATIO)) <= 2
        assert abs(box[1] - int(1000 * POST_MARGIN_RATIO)) <= 2

    def test_story_brand_top_center(self, tmp_path):
        source = self._image(tmp_path, "story.png", (1080, 1920))
        result = apply_brand(source, "TK", kind="story")
        assert result is not None
        box = self._diff_box(source, result.path)
        assert box[1] >= STORY_ZONE_TOP
        assert box[3] <= STORY_ZONE_BOTTOM
        assert box[2] - box[0] <= int(1080 * STORY_MAX_WIDTH_RATIO)
        assert abs((box[0] + box[2]) / 2 - 540) <= 2

    def test_template_branding_detected(self):
        assert template_is_branded("макет с логотипом")
        assert template_is_branded("Жидкий хлеб — акция")
        assert template_is_branded("brand_2026.png")
        assert not template_is_branded("фон 1.png")
        assert not template_is_branded()

    def test_unknown_location_gets_no_brand(self, tmp_path):
        source = self._image(tmp_path)
        assert apply_brand(source, "UNKNOWN") is None


class TestVisibleContactText:
    """Пункт 2: лимиты считаются по видимому тексту, ссылка живёт в сущности."""

    def test_visible_text_hides_booking_url(self):
        block = contact_block(_contacts())
        assert "https://n1411846.yclients.ru" in block
        assert "https://n1411846.yclients.ru" not in visible_text(block)
        assert visible_text(block).endswith("Запишись")
        assert visible_length(block) < len(block)

    def test_entity_offsets_are_utf16(self):
        text, entities = prepare_for_send("📍 Точка Красоты\n📞 +7 (985) 333-08-69\nЗапишись: https://n1411846.yclients.ru")
        assert len(entities) == 1
        entity = entities[0]
        assert _utf16_slice(text, entity["offset"], entity["length"]) == "Запишись"
        # В Python-символах смещение меньше: 📍 и 📞 занимают по две единицы.
        assert entity["offset"] > text.index("Запишись")

    def test_no_entities_without_booking_url(self):
        contacts = contacts_from_profile("ZH_L", ZH_PROFILE)
        text, entities = prepare_for_send(contact_block(contacts))
        assert entities == ()
        assert "Запишись" not in text


class TestStoryCaptionContacts:
    """Пункт 3: контакты в подписи сторис по приоритету, на картинке их нет."""

    @staticmethod
    def _draft(**overrides):
        values = {
            "topic": "Уход за волосами",
            "title": "Уход за волосами",
            "text": "Спокойный зимний уход за волосами в салоне.",
            "cta": "Записаться",
        }
        values.update(overrides)
        return replace(valid_post_tk(), **values)

    @staticmethod
    def _payload(caption: str) -> str:
        import json

        return json.dumps(
            {
                "title": "Уход за волосами",
                "offer": "Питание и блеск",
                "cta": "Записаться",
                "caption": caption,
            },
            ensure_ascii=False,
        )

    def test_caption_keeps_phone_telegram_and_booking(self):
        caption = "Зимний уход за волосами: питание, блеск и мягкость."
        story = generate_story_text(
            self._draft(),
            llm=lambda s, u, t: self._payload(caption),
            contacts=_contacts(),
        )
        lines = story.caption.splitlines()
        assert lines[0].startswith("Зимний уход")
        assert "📞 +7 (985) 333-08-69" in lines
        assert "Telegram: @tochkamenzhinskogo" in lines
        assert any(line.startswith("Запишись: https") for line in lines)
        assert visible_length(story.caption) <= STORY_CAPTION_LIMIT
        assert lines.index("📞 +7 (985) 333-08-69") < lines.index(
            "Telegram: @tochkamenzhinskogo"
        )

    def test_long_caption_shortened_contacts_kept(self):
        # Приоритет у контактов: подпись сокращается, блок остаётся целиком.
        caption = ("Уход " * 40).strip()
        story = generate_story_text(
            self._draft(),
            llm=lambda s, u, t: self._payload(caption),
            contacts=_contacts(),
        )
        assert "📞 +7 (985) 333-08-69" in story.caption
        assert "Telegram: @tochkamenzhinskogo" in story.caption
        assert "Запишись: https://n1411846.yclients.ru" in story.caption
        assert story.caption.splitlines()[0] != caption
        assert visible_length(story.caption) <= STORY_CAPTION_LIMIT

    def test_caption_drops_piece_whole_when_it_does_not_fit(self):
        from rag_assistant.content.story import _build_caption

        huge = "Telegram: @" + "x" * 190
        caption, _added = _build_caption(
            "Короткая подпись поста.",
            draft=self._draft(),
            values={},
            pieces=(
                "📞 +7 (985) 333-08-69",
                huge,
                "Запишись: https://n1411846.yclients.ru",
            ),
        )
        assert "📞 +7 (985) 333-08-69" in caption
        assert huge not in caption
        assert "xxxx" not in caption
        assert "Запишись" not in caption
        assert visible_length(caption) <= STORY_CAPTION_LIMIT

    def test_caption_without_contacts_has_no_contact_lines(self):
        story = generate_story_text(
            self._draft(),
            llm=lambda s, u, t: self._payload("Короткая подпись без контактов."),
        )
        assert "📞" not in story.caption
        assert "Telegram" not in story.caption

    def test_disclaimer_goes_before_contacts(self):
        draft = self._draft(
            topic="Окрашивание волос", title="Окрашивание волос",
            text="Окрашивание волос: есть противопоказания.",
        )
        payload = self._payload("Окрашивание: стойкий цвет.")
        story = generate_story_text(
            draft, llm=lambda s, u, t: payload, contacts=_contacts()
        )
        assert story.disclaimer_added is True
        assert SHORT_DISCLAIMER in story.caption
        assert story.caption.index(SHORT_DISCLAIMER) < story.caption.index("📞")
        assert visible_length(story.caption) <= STORY_CAPTION_LIMIT

    def test_contacts_not_drawn_on_story_image(self, tmp_path):
        from PIL import Image

        background = tmp_path / "bg.png"
        Image.new("RGB", (1080, 1920), (60, 70, 80)).save(background)
        story = generate_story_text(
            self._draft(),
            llm=lambda s, u, t: self._payload("Зимний уход за волосами."),
            contacts=_contacts(),
        )
        image = render_story_image(
            background, story, output_dir=tmp_path, publication_id="pub"
        )
        overlay = image.overlay_text
        assert "📞" not in overlay
        assert "@tochkamenzhinskogo" not in overlay
        assert "Запишись" not in overlay


class TestCliPostContacts:
    """Пункт 3в: CLI «пост по плану» пишет контакты в файл черновика."""

    def test_cli_saves_contacts_without_mutating_generated_draft(
        self, tmp_path, monkeypatch
    ):
        from rag_assistant import cli
        from rag_assistant.content import drafts as drafts_module
        from rag_assistant.content import facts as facts_module
        from rag_assistant.content import post_generator

        plan = {**plan_row(PLAN_TK), "status": "draft"}

        class _Writer:
            def find_plan_row(self, plan_id, date="", topic=""):
                return plan

            def read_plans(self):
                return [plan]

            def read_publications(self):
                return []

        draft = replace(
            valid_post_tk(), text="Зимний уход за волосами. Мастер подберёт уход."
        )
        saved: dict = {}
        monkeypatch.setattr(cli, "build_sheets_writer", lambda: _Writer())
        monkeypatch.setattr(
            cli, "_draft_path", lambda publication_id: tmp_path / "draft.json"
        )
        monkeypatch.setattr(
            post_generator, "generate_post", lambda *args, **kwargs: draft
        )
        monkeypatch.setattr(
            facts_module, "collect_facts", lambda *args, **kwargs: facts_tk()
        )
        monkeypatch.setattr(
            drafts_module,
            "save_post_draft",
            lambda value: saved.setdefault("draft", value),
        )

        result = cli.run_generate_post(plan["plan_id"])

        assert result == draft
        assert "📞 +7 (985) 333-08-69" in saved["draft"].text
        assert "Telegram: @tochkamenzhinskogo" in saved["draft"].text


class TestBrandFlags:
    """Пункт 5: второй раз бренд не накладывается; флаг макета учитывается."""

    def test_template_flag_marks_branded(self):
        assert template_is_branded("фон 1.png", flag=True)
        assert not template_is_branded("фон 1.png", flag=False)

    def test_story_render_skips_brand_for_branded_template(self, tmp_path, monkeypatch):
        from PIL import Image

        import rag_assistant.content.branding as branding

        calls: list[str] = []

        def fake_paste(image, location_id, *, kind="post"):
            calls.append(kind)
            return image, "logo"

        monkeypatch.setattr(branding, "paste_brand", fake_paste)
        background = tmp_path / "bg.png"
        Image.new("RGB", (1080, 1920), (40, 50, 60)).save(background)
        story = StoryText(title="Заголовок", offer="Оффер", cta="Записаться")

        skipped = render_story_image(
            background,
            story,
            output_dir=tmp_path,
            publication_id="skip",
            location_id="TK",
            brand=False,
        )
        assert calls == []
        assert skipped.brand_applied == ""

        rendered = render_story_image(
            background,
            story,
            output_dir=tmp_path,
            publication_id="brand",
            location_id="TK",
        )
        assert calls == ["story"]
        assert rendered.brand_applied == "logo"

    def test_bot_brand_flag_follows_template(self):
        from types import SimpleNamespace

        from rag_assistant.bot.handlers import TelegramBot

        bot = TelegramBot()
        assert bot._story_brand_enabled(None) is True
        assert (
            bot._story_brand_enabled(
                SimpleNamespace(visual_template_branded=False)
            )
            is True
        )
        assert (
            bot._story_brand_enabled(SimpleNamespace(visual_template_branded=True))
            is False
        )

    def test_bank_template_with_logo_is_branded_once(self, tmp_path):
        from types import SimpleNamespace

        from PIL import Image

        from rag_assistant.bot.handlers import TelegramBot
        from rag_assistant.content.media_bank import MediaFile, MediaResolution

        source = tmp_path / "TK-logo.png"
        Image.new("RGB", (1024, 1536), (20, 30, 40)).save(source)
        files = (MediaFile(file_id="f1", name=source.name, local_path=source),)

        class _Resolver:
            def resolve(
                self,
                location_id,
                *,
                topic="",
                format_name="",
                limit=5,
                download=True,
            ):
                return MediaResolution(files=files)

        bot = TelegramBot(media_resolver_factory=lambda: _Resolver())
        session = SimpleNamespace(
            visual_mode="bank",
            post_format="post",
            visual_template_branded=False,
            user_visual_paths=(),
            visual_generated=False,
        )
        outcome = bot._apply_visual(
            1, replace(valid_post_tk(), post_format="post"), session
        )
        # Имя файла содержит «logo» — макет уже брендирован.
        assert session.visual_template_branded is True
        assert outcome.draft.visual_paths == (str(source),)
        assert outcome.photo_paths == (str(source),)
        assert outcome.brand_applied == ""


class TestPhoneFormatting:
    """Запуск 10б: телефон без «+7» из таблицы показывается как «+7 (…)»."""

    @staticmethod
    def _raw_contacts():
        """Профиль как в таблице: телефон числом без кода страны."""
        return contacts_from_profile("TK", {**TK_PROFILE, "phone": 9853330869.0})

    def test_format_phone_russian_variants(self):
        expected = "+7 (985) 333-08-69"
        for value in (
            "89853330869",
            "79853330869",
            "+79853330869",
            "+7 985 333 08 69",
            "8 (985) 333-08-69",
            "+7(985)333-08-69",
            "+7 (985) 333 08 69",
            "985 333 08 69",
            "9853330869",
            9853330869,
            9853330869.0,
            "9853330869.0",
        ):
            assert format_phone(value) == expected, value

    def test_format_phone_keeps_foreign_numbers(self):
        for value in ("+380 44 123 45 67", "+1 (212) 555-0123", "+49 30 123456"):
            assert format_phone(value) == value
        assert format_phone("") is None
        assert format_phone(None) is None

    def test_phone_key_equates_formats(self):
        keys = {
            phone_key(value)
            for value in (
                9853330869.0,
                "9853330869",
                "89853330869",
                "+7 (985) 333-08-69",
                "8 985 333 08 69",
            )
        }
        assert keys == {"79853330869"}

    def test_post_block_shows_plus7_for_numeric_table_phone(self):
        contacts = self._raw_contacts()
        assert contacts.phone == "+7 (985) 333-08-69"
        block = contact_block(contacts)
        assert "📞 +7 (985) 333-08-69" in block
        assert "9853330869.0" not in block

    def test_profile_lines_use_formatted_phone(self):
        facts = Facts(
            location_id="TK",
            profile={"address": "Москва, ул. Менжинского, 27", "phone": "89853330869"},
        )
        lines = profile_lines(facts)
        assert "Записаться можно по телефону +7 (985) 333-08-69." in lines

    def test_story_caption_shows_plus7(self):
        import json

        draft = replace(
            valid_post_tk(),
            topic="Уход за волосами",
            title="Уход за волосами",
            text="Спокойный зимний уход за волосами в салоне.",
            cta="Записаться",
        )
        payload = json.dumps(
            {
                "title": "Уход за волосами",
                "offer": "Питание и блеск",
                "cta": "Записаться",
                "caption": "Зимний уход за волосами.",
            },
            ensure_ascii=False,
        )
        story = generate_story_text(
            draft,
            llm=lambda s, u, t: payload,
            contacts=self._raw_contacts(),
        )
        assert "📞 +7 (985) 333-08-69" in story.caption

    def test_cgq_accepts_same_number_in_other_formats(self):
        base = valid_post_tk()
        draft = replace(
            base,
            text=base.text + "\nЗвоните 8 (985) 333-08-69 или 79853330869.",
        )
        report = validate_post_draft(
            draft,
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        codes = {issue.code for issue in report.issues}
        assert "foreign_contact" not in codes
        assert "missing_contacts" not in codes

    def test_cgq_accepts_formatted_text_with_numeric_profile_phone(self):
        facts = replace(
            facts_tk(), profile={**facts_tk().profile, "phone": 9853330869.0}
        )
        draft = replace(
            valid_post_tk(),
            text=valid_post_tk().text + "\n📞 +7 (985) 333-08-69",
        )
        report = validate_post_draft(
            draft,
            facts=facts,
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        codes = {issue.code for issue in report.issues}
        assert "foreign_contact" not in codes
        assert "missing_contacts" not in codes

    def test_cgq_still_reports_other_number(self):
        draft = replace(
            valid_post_tk(),
            text=valid_post_tk().text + "\nЗвоните 8 (900) 111-22-33.",
        )
        report = validate_post_draft(
            draft,
            facts=facts_tk(),
            today=TODAY,
            with_judge=False,
            check_contacts=True,
        )
        foreign = [issue for issue in report.issues if issue.code == "foreign_contact"]
        assert foreign
        assert any("8 (900) 111-22-33" == issue.evidence for issue in foreign)

    def test_duplicate_block_not_added_for_other_phone_format(self):
        contacts = self._raw_contacts()
        text = "Текст поста.\n\n📞 8 985 333 08 69"
        updated, added = append_contact_block(text, contacts)
        assert added is False
        assert updated == text

    def test_strip_keeps_same_number_in_other_format(self):
        text = "Пишите 8 985 333 08 69 или звоните +7 (999) 111-22-33."
        cleaned, fixes = strip_foreign_contacts(text, self._raw_contacts())
        assert "8 985 333 08 69" in cleaned
        assert "999" not in cleaned
        assert fixes

    def test_prompt_and_context_show_formatted_phone(self):
        from rag_assistant.content.post_prompt import collect_prompt_facts

        facts = Facts(
            location_id="TK",
            profile={
                "location_id": "TK",
                "address": "Москва, ул. Менжинского, 27",
                "phone": 9853330869.0,
            },
        )
        assert "— телефон: +7 (985) 333-08-69" in facts.context()
        prompt_facts = collect_prompt_facts(
            {"location_id": "TK", "date": "01.12.2026", "topic": "Уход"},
            facts,
            platform="Telegram",
            today=TODAY,
        )
        assert prompt_facts.profile["phone"] == "+7 (985) 333-08-69"

