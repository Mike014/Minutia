from src.pii import PiiMasker, unmask

TEXT = (
    "Scrivimi a mario.rossi@example.com oppure chiama il 333 1234567. "
    "Il CF è RSSMRA80A01H501U, IBAN IT60X0542811101000000123456, "
    "ufficio in via Roma 12."
)


def test_structured_pii_is_masked():
    m = PiiMasker().mask(TEXT)
    for raw in ("mario.rossi@example.com", "333 1234567", "RSSMRA80A01H501U", "IT60X0542811101000000123456", "via Roma 12"):
        assert raw not in m.text, raw
    kinds = {t.split("_")[0].strip("[") for t in m.mapping}
    assert kinds == {"EMAIL", "TEL", "CF", "IBAN", "INDIRIZZO"}


def test_unmask_restores_original():
    m = PiiMasker().mask(TEXT)
    assert unmask(m.text, m.mapping) == TEXT


def test_same_value_gets_same_token():
    m = PiiMasker().mask("a@b.it poi ancora a@b.it")
    assert len(m.mapping) == 1
    token = next(iter(m.mapping))
    assert m.text == f"{token} poi ancora {token}"


def test_tokens_do_not_collide_across_calls():
    masker = PiiMasker()
    first = masker.mask("a@b.it")
    second = masker.mask("c@d.it")
    assert set(first.mapping).isdisjoint(second.mapping)


def test_text_without_pii_is_unchanged():
    m = PiiMasker().mask("decidiamo il budget del progetto")
    assert m.text == "decidiamo il budget del progetto"
    assert m.mapping == {}


def test_token_prefix_does_not_break_unmask():
    # [TEL_1] must not corrupt [TEL_12]
    mapping = {"[TEL_1]": "111", "[TEL_12]": "222"}
    assert unmask("[TEL_12] e [TEL_1]", mapping) == "222 e 111"


def test_ner_status_reports_regex_only_without_presidio():
    masker = PiiMasker()
    masker.mask("ciao")
    assert "regex" in masker.ner_status or "Presidio attivo" in masker.ner_status
