"""Standard disclaimers appended to every description and caption (English and Hindi)."""
from __future__ import annotations

import os

FULL = {
    "en": ("Disclaimer: This is an AI-assisted retelling inspired by the Ramayana, the Mahabharata and the Puranas. The "
           "narration, images and voice are AI-generated. These stories are told differently across texts and traditions, "
           "so details may vary. It is made with devotion and respect, with no intention to hurt anyone's religious "
           "sentiments. For authoritative understanding please read the original scriptures and consult scholars and elders."),
    "hi": ("अस्वीकरण: यह रामायण, महाभारत और पुराणों से प्रेरित एआई की सहायता से बनाई गई पुनर्कथा है। कथा-वाचन, चित्र और आवाज़ "
           "एआई द्वारा बनाए गए हैं। अलग-अलग ग्रंथों और परंपराओं में ये कथाएँ भिन्न रूप में मिलती हैं, इसलिए विवरण भिन्न हो सकते हैं। "
           "यह श्रद्धा और सम्मान के साथ बनाई गई है और किसी की धार्मिक भावनाओं को ठेस पहुँचाना इसका उद्देश्य नहीं है। प्रामाणिक "
           "जानकारी के लिए मूल ग्रंथ पढ़ें और विद्वानों व बड़ों से परामर्श करें।"),
}
SHORT = {
    "en": "AI-assisted retelling inspired by the epics; versions vary across traditions. Made with respect, with no intent to hurt religious sentiments.",
    "hi": "महाकाव्यों से प्रेरित एआई-सहायता प्राप्त पुनर्कथा; परंपराओं में भिन्नता संभव है। श्रद्धा से बनी, किसी की भावना को ठेस पहुँचाने का उद्देश्य नहीं।",
}


KIDS = {
    "en": ("Disclaimer: This is an AI-generated cartoon made for children. The story, pictures and voice are AI-created and simplified "
           "from folk tales, fables and the Indian epics, so details may differ from the original texts. Made with love and respect, "
           "with no intention to hurt anyone's feelings. Please watch with your child and read the original stories together."),
    "hi": ("अस्वीकरण: यह बच्चों के लिए एआई द्वारा बनाया गया कार्टून है। कहानी, चित्र और आवाज़ एआई से बनाए गए हैं और लोककथाओं, नीति-कथाओं "
           "तथा भारतीय महाकाव्यों से सरल रूप में ली गई हैं, इसलिए मूल ग्रंथों से अंतर हो सकता है। यह प्रेम और सम्मान से बनाया गया है, किसी की "
           "भावना को ठेस पहुँचाना उद्देश्य नहीं है। कृपया बच्चे के साथ देखें और मूल कहानियाँ साथ बैठकर पढ़ें।"),
}
KIDS_SHORT = {
    "en": "AI-generated cartoon for children, simplified from folk tales and the epics. Made with love and respect.",
    "hi": "बच्चों के लिए एआई-निर्मित कार्टून, लोककथाओं और महाकाव्यों से सरल रूप में। प्रेम और सम्मान से बनाया गया।",
}


def enabled() -> bool:
    return os.getenv("DISCLAIMER", "true").lower() in ("1", "true", "yes")


def text(language: str = "en", short: bool = False, kids: bool = False) -> str:
    """The disclaimer for `language` (falls back to English); empty when switched off."""
    if not enabled():
        return ""
    table = (KIDS_SHORT if short else KIDS) if kids else (SHORT if short else FULL)
    return table.get(language, table["en"])
