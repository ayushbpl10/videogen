"""Specialized storytelling archetypes for Hindu epics (Ramayana, Mahabharata, Puranas).

Provides tailored narrative structures, hook formulas, and dramatic tension rules for four classic epic storytelling modes:
- dharma_sankat: Moral dilemmas where two righteous duties clash (e.g. Karna's loyalty vs dharma, Bhishma's vow)
- shaap_vardaan: Curses, boons, and the inescapable web of karma spanning across lifetimes
- veer_gatha: Supreme valor, sacrificial stands against impossible odds (e.g. Abhimanyu, Jatayu)
- rahasya_bodh: Philosophical mysteries, divine riddles, and cosmic revelations (e.g. Yaksha Prashna, Gita)
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Archetype:
    key: str
    name: str
    hindi_name: str
    description: str
    narrative_focus: str
    hook_guidance_en: str
    hook_guidance_hi: str
    story_beats_en: str
    story_beats_hi: str


EPIC_ARCHETYPES: dict[str, Archetype] = {
    "dharma_sankat": Archetype(
        key="dharma_sankat",
        name="Moral Dilemma (Dharma Sankat)",
        hindi_name="धर्म संकट (Dharma Sankat)",
        description="A soul caught between two righteous obligations where choosing either brings profound grief.",
        narrative_focus="Explore the tragic weight of righteous duty. Emphasize that neither choice was evil; dharma demanded impossible sacrifice.",
        hook_guidance_en="Open with the agonizing choice: 'Would you break a sacred vow, or watch your family fall?'",
        hook_guidance_hi="प्रारंभिक पंक्ति में दोहरे कर्तव्य का द्वंद्व उभारें: 'जब धर्म और निष्ठा आमने-सामने हों, तो एक राजा क्या चुने?'",
        story_beats_en="1. The irreconcilable clash of two sacred duties. 2. The internal turmoil and wise counsel. 3. The decisive stand taken for higher truth. 4. The lasting lesson on righteous sacrifice.",
        story_beats_hi="1. दो पवित्र वचनों या कर्तव्यों का टकराव। 2. हृदय का मंथन और मौन वेदना। 3. परम धर्म के लिए लिया गया कठोर निर्णय। 4. भावी पीढ़ियों के लिए धर्म का अमर संदेश।",
    ),
    "shaap_vardaan": Archetype(
        key="shaap_vardaan",
        name="Curse & Boon (Karmic Destiny)",
        hindi_name="शाप और वरदान (Shaap aur Vardaan)",
        description="The unbroken chain of karma where past boons and fateful curses echo across ages.",
        narrative_focus="Trace the karmic thread connecting cause and consequence. Show that even kings and gods walk under the law of karma.",
        hook_guidance_en="Open with the ancient decree: 'A single word uttered in grief changed the fate of an entire dynasty.'",
        hook_guidance_hi="प्राचीन शाप या वरदान का रहस्यमयी सूत्र: 'एक ऋषि का दिया शाप पीढ़ियों बाद महाविनाश का कारण कैसे बना?'",
        story_beats_en="1. The fateful deed and the pronounced boon or curse. 2. Decades of peace masking the approaching shadow. 3. The exact moment destiny collects its debt. 4. The supreme reminder that karma spares no one.",
        story_beats_hi="1. प्रारब्ध की घटना और ऋषि का शाप या ईश्वरीय वरदान। 2. समय का चक्र और भूल जाने का भ्रम। 3. नियति का वह क्षण जब शाप फलीभूत हुआ। 4. कर्मफल की अटलता का दर्शन।",
    ),
    "veer_gatha": Archetype(
        key="veer_gatha",
        name="Heroic Valor & Stand (Veer Gatha)",
        hindi_name="वीर गाथा (Veer Gatha)",
        description="Unflinching courage against overwhelming odds where honor and devotion transcend mortality.",
        narrative_focus="Highlight the purity of selfless courage. A hero does not calculate odds; they fight because truth must be defended.",
        hook_guidance_en="Open with the defiant stand: 'He was outnumbered ten to one, but retreating was never an option.'",
        hook_guidance_hi="वीरता और शौर्य की गर्जना: 'जब सब जानते थे कि अंत निश्चित है, तब उस अकेले योद्धा ने क्या किया?'",
        story_beats_en="1. The looming, invincible threat. 2. The fearless decision to charge forward without hesitation. 3. The clash of supreme wills and unmatched skill. 4. The immortal glory that outlived the battlefield.",
        story_beats_hi="1. महाबली शत्रु और असंभव चुनौतियाँ। 2. बिना किसी भय के रणभूमि में उतरने का शौर्य। 3. पराक्रम, अस्त्र-शस्त्र और धर्म की रक्षा का संग्राम। 4. नश्वर देह का त्याग और अमर कीर्ति।",
    ),
    "rahasya_bodh": Archetype(
        key="rahasya_bodh",
        name="Divine Wisdom & Mystery (Rahasya Bodh)",
        hindi_name="रहस्य बोध (Rahasya Bodh)",
        description="A divine riddle or cosmic encounter that peels back illusion and reveals eternal truth.",
        narrative_focus="Maintain an air of quiet reverence and philosophical depth. Guide the viewer from perplexity to profound spiritual realization.",
        hook_guidance_en="Open with the paradox: 'Four answers brought the dead back to life, but what was the final riddle?'",
        hook_guidance_hi="गूढ़ प्रश्न और आत्मज्ञान: 'चार ऐसे प्रश्न जिन्होंने मृत्यु के देवता को भी झुकने पर विवश कर दिया।'",
        story_beats_en="1. The mysterious encounter and the life-or-death challenge. 2. The subtle questions that test wisdom, not strength. 3. The flawless, profound answers revealing spiritual truth. 4. The grace that transforms the seeker.",
        story_beats_hi="1. मायावी संकट और जीवन-मरण की परीक्षा। 2. गूढ़ प्रश्न जो बल नहीं, विवेक की थाह लेते हैं। 3. धर्मराज या गुरु के अकाट्य उत्तर। 4. अज्ञान का निवारण और परम सत्य का प्रकाश।",
    ),
}

def _arch_pat(en: str, hi: str) -> re.Pattern:
    return re.compile(rf"\b(?:{en})\b|(?<![\u0900-\u097f])(?:{hi})(?![\u0900-\u097f])", re.I)


_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("dharma_sankat", _arch_pat("dharma|duty|refused|vow|promise|moral|dilemma|choice|divided|oath", "कर्तव्य|धर्म|वचन|प्रतिज्ञा")),
    ("shaap_vardaan", _arch_pat("curse|boon|destiny|fate|karma|prophecy|prediction|shaap|vardan", "शाप|वरदान|भाग्य|नियति|कर्मफल")),
    ("veer_gatha", _arch_pat(r"fought|battle|stand|brave|warrior|sacrific\w*|die|hero|valiant|vulture|shield|bow|arrow", "युद्ध|शौर्य|वीर|बलिदान|संग्राम|तीर")),
    ("rahasya_bodh", _arch_pat("question|mystery|wisdom|secret|truth|riddle|enigma|divine|saved|life|vision", "प्रश्न|रहस्य|ज्ञान|बोध|सत्य|माया")),
)


def detect_archetype(topic: str, context: str = "") -> Archetype:
    """Select the most fitting epic archetype based on keywords in the topic or context."""
    combined = f"{topic} {context}"
    for key, pat in _PATTERNS:
        if pat.search(combined):
            return EPIC_ARCHETYPES[key]
    return EPIC_ARCHETYPES["dharma_sankat"]


def prompt_guidance(arch: Archetype, language: str = "en") -> str:
    """Generate prompt instructions reinforcing the narrative archetype."""
    if language == "hi":
        return (
            f"\n## कथा विधा (Story Archetype): {arch.hindi_name}\n"
            f"- भाव: {arch.narrative_focus}\n"
            f"- हुक प्रेरणा: {arch.hook_guidance_hi}\n"
            f"- कथानक चरण: {arch.story_beats_hi}\n"
        )
    return (
        f"\n## Narrative Archetype: {arch.name}\n"
        f"- Core Focus: {arch.narrative_focus}\n"
        f"- Hook Technique: {arch.hook_guidance_en}\n"
        f"- Story Progression: {arch.story_beats_en}\n"
    )
