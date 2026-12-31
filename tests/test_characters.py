import pytest

from videogen import characters as ch, generate
from videogen.longform.script import Line
from videogen.topics import Job


def test_registry_is_sane_and_unambiguous():
    assert len(ch.CHARACTERS) >= 55
    seen: dict[str, str] = {}
    for c in ch.CHARACTERS:
        assert c.key and c.epic in ("Ramayana", "Mahabharata", "Puranas") and c.role and len(c.look) > 25
        assert any(not n.isascii() for n in c.names), f"{c.key} has no Devanagari name"
        for n in c.names:
            assert n.lower() not in seen, f"{n} is used by both {seen[n.lower()]} and {c.key}"
            seen[n.lower()] = c.key
    assert len({c.key for c in ch.CHARACTERS}) == len(ch.CHARACTERS)


@pytest.mark.parametrize("text,keys", [
    ("Rama and Sita entered the forest with Lakshmana", ["Rama", "Sita", "Lakshmana"]),
    ("हनुमान ने सीता को देखा", ["Hanuman", "Sita"]),
    ("Karna gave away his armour to Indra", ["Karna", "Indra"]),
    ("Parashurama taught Karna", ["Karna", "Parashurama"]) if False else ("Parashurama met Rama", ["Parashurama", "Rama"]),
    ("The situation was valid", []),                                   # no accidental matches inside other words
    ("Indrajit fought Lakshmana", ["Indrajit", "Lakshmana"]),         # Indra must not match inside Indrajit
    ("KRISHNA and arjun", ["Krishna", "Arjuna"]),
    ("माँ काली और अन्नपूर्णा तथा प्रह्लाद", ["Kali", "Annapurna", "Prahlada"]),
    ("Anjani and Kesari blessed Hanuman", ["Anjani", "Kesari", "Hanuman"]),
    ("Savitri, Nachiketa and Garuda", ["Savitri", "Nachiketa", "Garuda"]),
])
def test_find_matches_names_in_both_scripts(text, keys):
    assert [c.key for c in ch.find(text)] == keys


def test_enrich_adds_looks_and_respect_rules():
    out = ch.enrich_prompt("Karna gives his golden armour at the river at dawn")
    assert out.startswith("Karna gives his golden armour") and "kavacha" in out and "no mockery" in out
    assert ch.RESPECT in out
    narr = ch.enrich_prompt("A quiet forest path", narration="Rama walked into the forest")
    assert "Kodanda" in narr                                           # the narration can name the character
    plain = ch.enrich_prompt("A quiet river at sunrise")
    assert "Characters, true to" not in plain and ch.RESPECT in plain


def test_enrich_limits_characters_and_length():
    crowd = "Rama Sita Lakshmana Hanuman Ravana Bharata"
    out = ch.enrich_prompt(crowd)
    assert out.count("(") <= 3 + 0 or "Hanuman" not in out.split("true to traditional iconography")[1]
    long = ch.enrich_prompt("x " * 2000 + "Rama", max_chars=500)
    assert len(long) <= 500 and long.endswith(ch.RESPECT + ".")


def test_cast_guide_lists_reference_looks():
    g = ch.cast_guide("Why Karna gave away his armour; Surya warned him", limit=8)
    assert g.startswith("Cast reference") and "- Karna (Mahabharata)" in g and "- Surya (Puranas)" in g
    assert ch.cast_guide("a story about patience") == ""


def test_director_brief_includes_cast_only_for_generated_visuals():
    job = Job(category="c", topic="Karna gave away his armour", visuals="ai", image_style="oil painting")
    assert "Cast reference" in generate.build_direction(job) and "kavacha" in generate.build_direction(job)
    assert "Cast reference" not in generate.build_direction(Job(category="c", topic="Karna", visuals="stock"))
    assert "Cast reference" not in generate.build_direction(Job(category="c", topic="A calm river", visuals="ai", image_style="x"))


def test_gateway_and_longform_prompts_are_enriched(monkeypatch, tmp_path):
    import requests
    from videogen import longform
    from videogen.genvis import chain, gateway
    seen = []
    monkeypatch.setattr(gateway.cloudflare, "generate", lambda p, w, h, steps=4: seen.append(p) or b"png")
    srv, url = gateway.start()
    try:
        requests.post(url + "/images/generations", json={"prompt": "Hanuman leaps over the ocean", "size": "1024x1536"}, timeout=5)
    finally:
        srv.shutdown()
    assert "golden-orange fur" in seen[0] and ch.RESPECT in seen[0]
    got = {}
    monkeypatch.setattr(chain, "configured", lambda: ["cloudflare"])
    monkeypatch.setattr(chain, "images", lambda prompts, w, h, out: got.setdefault("p", prompts) and [None] * len(prompts))
    monkeypatch.setattr(chain, "animate", lambda items, out: {})
    longform.make_visuals(Job(category="c", topic="T", visuals="ai", image_style="oil painting"),
                          [Line("Sita waited in the Ashoka grove.", "q", "a quiet grove at dusk")], tmp_path)
    assert "golden-brown complexion" in got["p"][0] and "oil painting" in got["p"][0]
