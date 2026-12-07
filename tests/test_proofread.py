"""Unit tests for Devanagari and Hindu character/proper noun proofreading."""
from pathlib import Path

import pytest
from PIL import Image

from videogen import characters, metadata, safety
from videogen.longform import cards
from videogen.metadata import Metadata
from videogen.topics import Job


def test_proofread_devanagari_corrections():
    # Empty or None
    assert characters.proofread_devanagari("") == ""

    # Ashok typo (the exact typo from user feedback)
    assert characters.proofread_devanagari("अषोक वृक्ष के नीचे") == "अशोक वृक्ष के नीचे"

    # Sita short-matra
    assert characters.proofread_devanagari("माता सिता की जय") == "माता सीता की जय"

    # Rama trailing aa
    assert characters.proofread_devanagari("श्री रामा का धनुष") == "श्री राम का धनुष"

    # Lakshmana common variants
    assert characters.proofread_devanagari("लछमन और लक्षमण और लक्ष्मन") == "लक्ष्मण और लक्ष्मण और लक्ष्मण"

    # Krishna, Draupadi, Bhishma
    assert characters.proofread_devanagari("क्रिशन और द्रोपदी और भीषम") == "कृष्ण और द्रौपदी और भीष्म"

    # Hanuman
    assert characters.proofread_devanagari("श्री हनुमाना और ह्नुमान और बजरंग बली") == "श्री हनुमान और हनुमान और बजरंगबली"

    # Vibhishana, Kumbhakarna, Dasharatha, Kaikeyi
    assert characters.proofread_devanagari("विभिशन, कुम्भकरण, दसरथ और कैकई") == "विभीषण, कुंभकर्ण, दशरथ और कैकेयी"

    # Ashwatthama, Yudhishthira, Drona, Shabari
    assert characters.proofread_devanagari("अश्वथामा, युधिश्ठिर, द्रोणचार्य, सबरी") == "अश्वत्थामा, युधिष्ठिर, द्रोणाचार्य, शबरी"

    # Sacred places and terms
    assert characters.proofread_devanagari("अयोद्ध्या नहीं अयोध्या और चक्रव्यूह") == "अयोध्या नहीं अयोध्या और चक्रव्यूह"

    # Clean text remains untouched
    clean = "श्री राम और लक्ष्मण ने सीता की खोज की"
    assert characters.proofread_devanagari(clean) == clean


def test_metadata_proofreads_titles_and_descriptions(monkeypatch):
    job = Job(category="ramayana", topic="अषोक वृक्ष के नीचे सिता", language="hi")
    score = {"scenes": [{"script_line": "अषोक वृक्ष के नीचे सिता बैठी थीं।"}]}

    # fallback metadata proofreads
    fb = metadata.fallback_metadata(job, score)
    assert "अशोक" in fb.title and "सीता" in fb.title
    assert "अशोक" in fb.description and "सीता" in fb.description

    # LLM metadata proofreads
    monkeypatch.setattr(metadata, "_endpoint", lambda: True)
    monkeypatch.setattr(metadata, "chat", lambda *a, **k: '{"title": "अषोक वाटिका में सिता", "ig_hook": "सिता की व्यथा", "description": "रामा की प्रतीक्षा", "hashtags": ["सिता"]}')
    meta = metadata.generate_metadata(job, score)
    assert meta.title == "अशोक वाटिका में सीता"
    assert meta.ig_hook == "सीता की व्यथा"
    assert "राम की प्रतीक्षा" in meta.description


def test_safety_vet_and_metadata_proofreads(monkeypatch):
    monkeypatch.setenv("SAFETY_REVIEW", "true")
    monkeypatch.setattr(safety, "review", lambda texts, *a, **k: safety.Report([]))
    vetted = safety.vet(["अषोक वाटिका", "माता सिता"], "topic", "hi")
    assert vetted == ["अशोक वाटिका", "माता सीता"]

    m = Metadata("अषोक वाटिका", "माता सिता", ig_hook="सिता")
    m_vetted = safety.vet_metadata(m, "topic", "hi")
    assert m_vetted.title == "अशोक वाटिका" and m_vetted.description == "माता सीता" and m_vetted.ig_hook == "सीता"


def test_cards_proofreads_thumbnails(tmp_path):
    img_out = tmp_path / "thumb.jpg"
    cards.short_thumbnail(img_out, "अषोक वाटिका में सिता", None, 200, 300)
    assert img_out.exists()
