"""Character library for Hindu epics and deities: canonical, respectful iconography so a generated image of Rama or
Krishna looks like Rama or Krishna (and the same in every scene), plus guard-rails every image prompt carries.

Names are matched in English and Devanagari. `enrich_prompt` appends the matching characters' looks and the respect
rules to an image prompt; `cast_guide` gives the script/visual director a reference sheet for a topic."""
from __future__ import annotations

import re
from dataclasses import dataclass

RESPECT = ("Reverent, dignified, traditional devotional art; divine avatars (Rama, Lakshmana, Krishna, Bharata, Arjuna) "
           "are strictly youthful and clean-shaven (NEVER old, NO beard, NO moustache, NO grey hair); deities and sages shown "
           "with calm divine grace and modest traditional attire; no mockery, caricature, comedy, nudity or gore; no text or logos")


CARTOON_RULES = ("Child-friendly animated cartoon storybook style, bright cheerful colours, soft warm lighting, big expressive eyes, "
                 "cute rounded character design, the same character design in every scene, gentle and never scary, no weapons aimed at "
                 "anyone, no blood, no gore, no nudity, no text or logos; deities and sages drawn with warmth and dignity, never mocked; "
                 "Rama, Lakshmana, Krishna, Bharata and Arjuna are always youthful and clean-shaven (never old, no beard); "
                 "Hanuman is a friendly monkey-faced vanara with golden fur and a tail")


@dataclass(frozen=True)
class Character:
    key: str
    epic: str
    names: tuple[str, ...]
    role: str
    look: str


def _c(key: str, epic: str, names: str, role: str, look: str) -> Character:
    return Character(key, epic, tuple(n.strip() for n in names.split("|")), role, look)


CHARACTERS: tuple[Character, ...] = (
    # ---- Ramayana
    _c("Rama", "Ramayana", "Rama|Sri Rama|Shri Ram|Ram|राम|श्रीराम", "prince of Ayodhya, seventh avatar of Vishnu",
       "strictly a youthful handsome prince with clean-shaven face (NEVER old, NO beard, NO moustache), luminous dark blue-green skin, lotus-shaped eyes, vermilion tilak, tall golden crown or ascetic matted hair, yellow silk pitambara, holding the Kodanda bow"),
    _c("Sita", "Ramayana", "Sita|Mata Sita|Janaki|सीता|जानकी", "princess of Mithila, Rama's wife",
       "strictly a radiant youthful princess (NEVER elderly or frail), warm golden-brown complexion, gentle luminous face, long dark braid, red and gold silk sari or simple ochre sari, gold jewellery and sindoor"),
    _c("Lakshmana", "Ramayana", "Lakshmana|Lakshman|लक्ष्मण", "Rama's devoted younger brother",
       "strictly a youthful alert warrior prince with clean-shaven face (NEVER old, NO beard), fair-brown skin, quiver and bow, simple ascetic attire, stern loyal expression"),
    _c("Hanuman", "Ramayana", "Hanuman|Hanumana|Bajrangbali|Maruti|हनुमान|बजरंगबली", "vanara devotee of Rama, son of Vayu",
       "strictly a divine monkey-faced vanara warrior with golden-orange fur and tail (NEVER a plain human man), muscular build, gold earrings, mace in hand, devotional humble posture"),
    _c("Ravana", "Ramayana", "Ravana|Ravan|रावण|दशानन", "scholar-king of Lanka with ten heads",
       "imposing king with ten crowned heads, dark complexion, thick moustaches, heavy golden armour and jewels, "
       "majestic and formidable, not a caricature"),
    _c("Bharata", "Ramayana", "Bharata|Bharat|भरत", "Rama's brother who ruled in his name",
       "strictly a youthful prince with clean-shaven face (NEVER old, NO beard), plain ascetic clothes carrying Rama's wooden sandals reverently on his head"),
    _c("Shatrughna", "Ramayana", "Shatrughna|Shatrughan|शत्रुघ्न", "Rama's youngest brother", "young prince, fair, bow at his side"),
    _c("Dasharatha", "Ramayana", "Dasharatha|Dashrath|दशरथ", "aged king of Ayodhya",
       "elderly regal king with grey beard, golden crown, white and gold royal robes, sorrowful dignified eyes"),
    _c("Kaikeyi", "Ramayana", "Kaikeyi|Kaikai|कैकेयी", "queen of Ayodhya", "queen in ornate green-and-gold silk sari and crown, "
       "conflicted intense expression"),
    _c("Kausalya", "Ramayana", "Kausalya|Kaushalya|कौशल्या", "Rama's mother", "gentle queen mother in a white-and-gold sari"),
    _c("Sumitra", "Ramayana", "Sumitra|सुमित्रा", "Lakshmana's mother", "calm queen in a simple blue sari"),
    _c("Jambavan", "Ramayana", "Jambavan|Jambavant|जामवंत|जाम्बवान", "wise bear-king",
       "elder bear-faced sage-warrior with thick dark fur and white-streaked mane, wise calm eyes"),
    _c("Sugriva", "Ramayana", "Sugriva|Sugreev|सुग्रीव", "vanara king of Kishkindha", "vanara king with golden-brown fur and a crown"),
    _c("Vali", "Ramayana", "Vali|Bali the vanara|बाली", "mighty vanara king", "very strong vanara with golden fur and a jewelled garland"),
    _c("Vibhishana", "Ramayana", "Vibhishana|Vibhishan|विभीषण", "Ravana's righteous brother",
       "dignified rakshasa prince with a calm face, blue-grey skin, simple crown, folded hands"),
    _c("Kumbhakarna", "Ramayana", "Kumbhakarna|Kumbhkaran|कुंभकर्ण|कुम्भकर्ण", "giant brother of Ravana", "colossal rakshasa warrior, dark skin, huge mace"),
    _c("Indrajit", "Ramayana", "Indrajit|Meghnad|Meghanada|इंद्रजीत|मेघनाद", "Ravana's warrior son", "young rakshasa prince in bright armour with bow, dark skin"),
    _c("Jatayu", "Ramayana", "Jatayu|जटायु", "noble vulture who fought for Sita", "huge golden-brown eagle-vulture with wide wings, brave and noble"),
    _c("Shabari", "Ramayana", "Shabari|Shabri|शबरी", "devoted forest ascetic", "elderly forest-dwelling woman in simple clothes offering berries with devotion"),
    _c("Angada", "Ramayana", "Angada|अंगद", "vanara prince, Vali's son", "young vanara warrior with armlets, firm stance"),
    _c("Valmiki", "Ramayana", "Valmiki|Valmik|वाल्मीकि", "sage who composed the Ramayana", "ascetic sage with long grey beard, saffron robes, palm-leaf manuscript, forest hermitage"),
    # ---- Mahabharata
    _c("Krishna", "Mahabharata", "Krishna|Shri Krishna|Krishn|कृष्ण|श्रीकृष्ण", "eighth avatar of Vishnu, Arjuna's charioteer and guide",
       "strictly an eternally youthful divine figure with clean-shaven face (NEVER old, NO beard), dark blue skin, peacock-feather crown, yellow silk pitambara, flute, flower garland, gentle knowing smile; on the battlefield as charioteer"),
    _c("Arjuna", "Mahabharata", "Arjuna|Arjun|अर्जुन", "greatest archer of the Pandavas",
       "strictly a youthful focused warrior prince with clean-shaven face (NEVER old, NO beard), diadem, quiver and Gandiva bow, white horses and chariot"),
    _c("Karna", "Mahabharata", "Karna|Karn|कर्ण", "generous warrior, son of Surya",
       "strictly a youthful radiant warrior with clean-shaven face (NEVER old, NO beard), golden natural armour (kavacha) and earrings (kundala), noble sorrowful bearing, bow in hand"),
    _c("Bhishma", "Mahabharata", "Bhishma|Bheeshma|भीष्म", "grandsire of the Kurus, vow-bound warrior",
       "venerable white-haired and white-bearded warrior in white robes, majestic and calm; at the end resting on a bed of arrows"),
    _c("Draupadi", "Mahabharata", "Draupadi|Panchali|Krishnaa|द्रौपदी|पांचाली", "queen of the Pandavas",
       "dignified dusky queen with long flowing dark hair, rich red-and-gold sari, strong proud bearing"),
    _c("Yudhishthira", "Mahabharata", "Yudhishthira|Yudhisthira|Yudhishtir|युधिष्ठिर", "eldest Pandava, king of dharma",
       "calm righteous king in white and gold with a modest crown, thoughtful truthful expression"),
    _c("Bhima", "Mahabharata", "Bhima|Bheem|भीम", "strongest Pandava", "massive muscular warrior with a huge mace (gada), dark-fair skin, fierce loyal eyes"),
    _c("Nakula", "Mahabharata", "Nakula|नकुल", "Pandava twin, master of horses", "handsome young prince with a sword beside horses"),
    _c("Sahadeva", "Mahabharata", "Sahadeva|Sahdev|सहदेव", "Pandava twin, wise astrologer", "thoughtful young prince, sword at his side"),
    _c("Duryodhana", "Mahabharata", "Duryodhana|Duryodhan|दुर्योधन", "eldest Kaurava", "proud powerful prince in red-gold armour with a golden crown and mace"),
    _c("Dushasana", "Mahabharata", "Dushasana|Dushasan|दुःशासन|दुशासन", "Kaurava prince", "haughty prince in ornate armour"),
    _c("Shakuni", "Mahabharata", "Shakuni|शकुनि", "Gandhara prince, master of dice", "lean cunning older prince with a thin beard, dice in hand, dark robes"),
    _c("Dhritarashtra", "Mahabharata", "Dhritarashtra|Dhritrashtra|धृतराष्ट्र", "blind king of Hastinapura", "blind elderly king in royal robes, sorrowful face"),
    _c("Gandhari", "Mahabharata", "Gandhari|Gandhari Devi|गांधारी", "queen who blindfolded herself", "dignified queen with a cloth blindfold over her eyes, royal sari"),
    _c("Kunti", "Mahabharata", "Kunti|Pritha|कुंती", "mother of the Pandavas", "noble mature queen in a white-edged sari, gentle and strong"),
    _c("Drona", "Mahabharata", "Drona|Dronacharya|Guru Drona|द्रोण|द्रोणाचार्य", "teacher of the Kuru princes in archery",
       "stern white-haired brahmin-warrior teacher in saffron and white, bow in hand"),
    _c("Ashwatthama", "Mahabharata", "Ashwatthama|Ashwathama|अश्वत्थामा", "Drona's son", "warrior with a radiant gem on his forehead, tense troubled expression"),
    _c("Abhimanyu", "Mahabharata", "Abhimanyu|अभिमन्यु", "Arjuna's brave young son", "very young heroic warrior in gold armour holding a chariot wheel"),
    _c("Ekalavya", "Mahabharata", "Ekalavya|Eklavya|एकलव्य", "Nishada prince and self-taught archer",
       "dedicated tribal youth with a simple loincloth, bow and quiver, practising before a clay statue of Guru Drona in a forest"),
    _c("Vidura", "Mahabharata", "Vidura|विदुर", "wise minister", "wise lean minister in plain white robes"),
    _c("Sanjaya", "Mahabharata", "Sanjaya|संजय", "narrator of the war", "composed court charioteer-advisor in simple robes"),
    _c("Vyasa", "Mahabharata", "Vyasa|Vyas|Ved Vyas|व्यास|वेदव्यास", "sage who composed the Mahabharata", "dark-skinned ascetic sage with matted hair and a saffron robe, writing"),
    _c("Ghatotkacha", "Mahabharata", "Ghatotkacha|Ghatotkach|घटोत्कच", "Bhima's mighty son", "gigantic powerful warrior with dark skin and a bald crowned head"),
    _c("Subhadra", "Mahabharata", "Subhadra|सुभद्रा", "Krishna's sister, Arjuna's wife", "graceful princess in a yellow sari"),
    _c("Parashurama", "Mahabharata", "Parashurama|Parshuram|परशुराम", "warrior-sage with an axe", "fierce ascetic warrior with matted hair and a battle axe (parashu)"),
    # ---- Deities
    _c("Vishnu", "Puranas", "Vishnu|Narayana|Narayan|विष्णु|नारायण", "preserver of the universe",
       "four-armed deity with blue skin holding conch, discus, mace and lotus, yellow silk, crown and garland, resting on the serpent Shesha"),
    _c("Shiva", "Puranas", "Shiva|Mahadev|Shankar|Shankara|शिव|महादेव|शंकर", "the destroyer and transformer",
       "meditating yogi with ash-smeared fair-blue skin, third eye, crescent moon and flowing Ganga in matted hair, blue throat, trident and damaru, serpent garland, tiger-skin seat"),
    _c("Brahma", "Puranas", "Brahma|ब्रह्मा", "the creator", "four-faced bearded deity seated on a lotus, holding the Vedas"),
    _c("Lakshmi", "Puranas", "Lakshmi|Laxmi|लक्ष्मी", "goddess of fortune", "radiant goddess in a red-gold sari on a lotus, gold coins flowing from her hand"),
    _c("Parvati", "Puranas", "Parvati|Uma|पार्वती", "divine mother, Shiva's consort", "serene goddess in a red sari with gentle strength"),
    _c("Durga", "Puranas", "Durga|Maa Durga|दुर्गा", "warrior goddess", "ten-armed goddess in red riding a lion, holding divine weapons, calm fierce compassion"),
    _c("Ganesha", "Puranas", "Ganesha|Ganesh|Ganpati|गणेश|गणपति", "remover of obstacles", "elephant-headed deity with a single tusk, round belly, modak sweet, mouse vehicle, red silk"),
    _c("Saraswati", "Puranas", "Saraswati|सरस्वती", "goddess of knowledge", "serene goddess in white playing the veena, seated on a white lotus with a swan"),
    _c("Indra", "Puranas", "Indra|इंद्र", "king of the devas", "regal deity with a crown holding the thunderbolt (vajra), riding the white elephant Airavata"),
    _c("Surya", "Puranas", "Surya|Surya Dev|सूर्य", "the sun god", "radiant golden deity in a chariot drawn by seven horses"),
    _c("Kartikeya", "Puranas", "Kartikeya|Murugan|Skanda|कार्तिकेय|मुरुगन", "god of war", "youthful warrior-deity with a spear (vel) and a peacock"),
    # ---- Goddesses & Shakti tradition
    _c("Kali", "Puranas", "Kali|Mahakali|Maa Kali|काली|महाकाली", "fierce compassionate goddess who destroys ego",
       "reverent traditional depiction of four-armed dark-blue goddess in red-bordered sari with divine luminous aura, dignified fierce compassion, no gore"),
    _c("Annapurna", "Puranas", "Annapurna|Maa Annapurna|अन्नपूर्णा", "goddess of nourishment and abundance",
       "serene goddess in red-and-gold silk sari seated on a throne holding a golden bowl of food and a ladle with warm compassionate eyes"),
    _c("Ganga", "Puranas", "Ganga|Maa Ganga|Ganges|गंगा|माँ गंगा", "sacred river goddess",
       "radiant goddess in white-and-silver silk sari riding a mythical makara, holding a golden water pot and lotus, flowing luminous waves"),
    _c("Savitri", "Mahabharata", "Savitri|सावित्री", "wise princess who won back Satyavan's life through wisdom",
       "dignified young princess in saffron-red silk sari with serene resolute eyes, standing calmly beneath a sacred banyan tree"),
    _c("Radha", "Puranas", "Radha|Radharani|राधा|राधारानी", "devoted divine figure of Vrindavan",
       "graceful youthful divine figure in radiant pink-and-gold silk sari, floral garland, serene affectionate smile in a lush Vrindavan grove"),
    _c("Meenakshi", "Puranas", "Meenakshi|Minakshi|मीनाक्षी", "warrior-queen goddess of Madurai",
       "regal goddess in emerald-green silk sari with golden crown, lotus and parrot perched gracefully on her shoulder"),
    _c("Yashoda", "Puranas", "Yashoda|Mata Yashoda|यशोदा", "loving foster mother of baby Krishna",
       "warm maternal village queen in traditional yellow-and-red sari with gentle joyful smile in a sunlit Gokul courtyard"),
    _c("Anjani", "Ramayana", "Anjani|Anjana|अंजनी|अंजना", "devoted mother of Hanuman",
       "serene noble vanara mother in saffron-and-gold sari with warm proud eyes, radiating maternal grace in a peaceful mountain hermitage"),
    _c("Kesari", "Ramayana", "Kesari|केसरी", "noble vanara chieftain, father of Hanuman",
       "dignified strong vanara warrior-king with golden-brown fur, royal armlets and calm protective stance"),
    _c("Ahalya", "Ramayana", "Ahalya|अहल्या", "sage-wife redeemed by Rama's grace",
       "serene dignified woman in simple ochre sari with folded hands in quiet forest light, radiant peaceful expression"),
    _c("Mandodari", "Ramayana", "Mandodari|मंदोदरी", "wise dignified queen of Lanka",
       "graceful royal queen in deep purple-and-gold sari and crown, wise sorrowful eyes speaking counsel with composure"),
    # ---- Puranic devotees, sages & iconic figures
    _c("Narada", "Puranas", "Narada|Narad|Narada Muni|नारद|नारद मुनि", "wandering celestial sage and storyteller",
       "radiant ascetic sage with topknot, saffron dhoti, holding a mahogany veena and wooden kartal cymbals with joyful devotional smile"),
    _c("Prahlada", "Puranas", "Prahlada|Prahlad|प्रह्लाद", "fearless child devotee of Vishnu",
       "strictly a calm serene young boy in simple white-and-yellow dhoti with folded hands, luminous unwavering faith and gentle smile"),
    _c("Dhruva", "Puranas", "Dhruva|Dhruv|ध्रुव", "young prince blessed as the pole star",
       "strictly a small peaceful royal child meditating beneath the night sky beside a single blazing star, simple silk dhoti, serene expression"),
    _c("Markandeya", "Puranas", "Markandeya|मार्कंडेय", "young sage saved by devotion to Shiva",
       "strictly a youthful ascetic sage boy with saffron dhoti and rudraksha beads, serene fearless devotion in soft temple glow"),
    _c("Agastya", "Ramayana", "Agastya|अगस्त्य", "short-statured mighty sage of Vedic and Ramayana lore",
       "dignified venerable ascetic sage with white beard, rudraksha beads, water pot and palm-leaf manuscripts, glowing spiritual calm"),
    _c("Vishwamitra", "Ramayana", "Vishwamitra|Vishvamitra|विश्वामित्र", "royal-sage mentor of Rama",
       "tall commanding sage with matted hair, saffron robes, serene intense eyes and wooden staff in sacred forest light"),
    _c("Nachiketa", "Puranas", "Nachiketa|नचिकेता", "fearless inquisitive boy of the Katha Upanishad",
       "strictly a thoughtful young Vedic student in simple white dhoti with sacred thread and calm fearless eyes"),
    _c("Garuda", "Puranas", "Garuda|Garud|गरुड़", "noble eagle mount of Vishnu",
       "majestic divine golden-winged eagle-warrior with outstretched wings, regal crown and folded hands in noble humility"),
    _c("Nandi", "Puranas", "Nandi|नंदी", "devoted sacred bull and gatekeeper of Shiva",
       "noble majestic white sacred bull adorned with golden bells and marigold garland, calm watchful devotional gaze"),
    _c("Balarama", "Mahabharata", "Balarama|Balaram|Baldev|बलराम|बलदेव", "Krishna's elder brother",
       "strictly a youthful strong fair-skinned prince with clean-shaven face (NEVER old, NO beard), blue silk garments, holding a traditional plough (hala)"),
    _c("Sudama", "Puranas", "Sudama|Kuchela|सुदामा|कुचेला", "humble childhood friend of Krishna",
       "gentle humble thin brahmin in simple patched white dhoti carrying a small cloth bundle of flattened rice (poha), warm sincere eyes"),
    _c("Mahabali", "Puranas", "Mahabali|King Bali|महाबली|बलि", "generous asura king who honoured his vow to Vamana",
       "noble regal king in ornate red-and-gold royal attire and crown, generous serene smile offering water in a sacred vow"),
)

_PATTERNS: list[tuple[Character, re.Pattern]] = []
for _ch in CHARACTERS:
    _alts = []
    for _n in _ch.names:
        _alts.append(rf"\b{re.escape(_n)}\b" if _n.isascii() else rf"(?<![\u0900-\u097f]){re.escape(_n)}(?![\u0900-\u097f])")
    _PATTERNS.append((_ch, re.compile("|".join(_alts), re.IGNORECASE)))


def find(text: str) -> list[Character]:
    """Characters mentioned in `text`, in order of first mention."""
    hits = [(m.start(), ch) for ch, pat in _PATTERNS if (m := pat.search(text))]
    return [ch for _, ch in sorted(hits, key=lambda h: h[0])]


def describe(chars: list[Character]) -> str:
    return " ".join(f"{c.key} ({c.role}): {c.look}." for c in chars)


def enrich_prompt(prompt: str, narration: str = "", limit: int = 3, max_chars: int = 1900, cartoon: bool = False) -> str:
    """Add canonical looks for the characters in the prompt/narration, then the respect rules (or, for the cartoon
    channel, the child-friendly cartoon rules). The prompt's own text always survives truncation, and a prompt that
    names nobody still gets the rules."""
    rules = CARTOON_RULES if cartoon else RESPECT
    named = find(f"{prompt} {narration}")[:limit]
    extra = (f" Characters, true to traditional iconography: {describe(named)}" if named else "") + f" {rules}."
    if len(extra) > max_chars - 40:                      # tiny limits: keep the rules, drop the looks
        extra = f" {rules}."
    room = max(max_chars - len(extra), 0)
    return (prompt[:room].rstrip() if len(prompt) > room else prompt.rstrip()) + extra


def cast_guide(text: str, limit: int = 8) -> str:
    """A reference sheet for the director: how each character in the topic is traditionally depicted."""
    named = find(text)[:limit]
    if not named:
        return ""
    return ("Cast reference (name characters explicitly in every visual_prompt so they are drawn consistently and in the "
            "traditional way):\n" + "\n".join(f"- {c.key} ({c.epic}): {c.role}; {c.look}." for c in named))


def _dev_word(pattern: str) -> re.Pattern:
    """Match a Devanagari word boundary without ASCII \\b boundary limitations on combining matras."""
    return re.compile(rf"(?<![ऀ-ॿ])(?:{pattern})(?![ऀ-ॿ])")


# Canonical Devanagari spellings of deities, characters, places and sacred nouns (fixing common LLM typos/transliteration errors)
CANONICAL_DEV_CORRECTIONS: tuple[tuple[re.Pattern, str], ...] = (
    # Ashok / Ashoka vatika / tree (common typo in Hindi LLM output: अषोक -> अशोक)
    (_dev_word(r"अषोक"), "अशोक"),
    # Sita (ensure long 'ii' matra)
    (_dev_word(r"सिता"), "सीता"),
    # Rama
    (_dev_word(r"रामा"), "राम"),
    # Lakshmana
    (_dev_word(r"लछमन|लक्षमण|लक्ष्मन"), "लक्ष्मण"),
    # Krishna
    (_dev_word(r"क्रिशन|कृष्णा(?!\s+(?:नदी|की))"), "कृष्ण"),
    # Draupadi
    (_dev_word(r"द्रोपदी"), "द्रौपदी"),
    # Hanuman
    (_dev_word(r"हनुमाना|ह्नुमान"), "हनुमान"),
    (_dev_word(r"बजरंग\s+बली"), "बजरंगबली"),
    # Bhishma
    (_dev_word(r"भीषम"), "भीष्म"),
    # Yudhishthira
    (_dev_word(r"युधिश्ठिर|युधिष्ठर"), "युधिष्ठिर"),
    # Drona
    (_dev_word(r"द्रोणचार्य"), "द्रोणाचार्य"),
    # Vibhishana
    (_dev_word(r"विभिशन|विभीषन"), "विभीषण"),
    # Kumbhakarna
    (_dev_word(r"कुंभकरण|कुम्भकरण"), "कुंभकर्ण"),
    # Ashwatthama
    (_dev_word(r"अश्वथामा"), "अश्वत्थामा"),
    # Dasharatha
    (_dev_word(r"दसरथ"), "दशरथ"),
    # Kaikeyi
    (_dev_word(r"कैकई"), "कैकेयी"),
    # Kausalya
    (_dev_word(r"कोशल्या"), "कौशल्या"),
    # Dhritarashtra
    (_dev_word(r"धृतराश्ट्र"), "धृतराष्ट्र"),
    # Shabari
    (_dev_word(r"सबरी"), "शबरी"),
    # Indra
    (_dev_word(r"इन्द्र"), "इंद्र"),
    # Bhima
    (_dev_word(r"भीमा"), "भीम"),
    # Jatayu
    (_dev_word(r"जटायू"), "जटायु"),
    # Sacred places & terms
    (_dev_word(r"वानपर्व"), "वन पर्व"),
    (_dev_word(r"अयोद्ध्या"), "अयोध्या"),
    (_dev_word(r"हस्तिनापुर"), "हस्तिनापुर"),
    (_dev_word(r"कुरुक्षेत्र"), "कुरुक्षेत्र"),
    (_dev_word(r"चित्रकूट"), "चित्रकूट"),
    (_dev_word(r"पंचवटी"), "पंचवटी"),
    (_dev_word(r"चक्रव्यूह"), "चक्रव्यूह"),
    (_dev_word(r"गोवर्धन"), "गोवर्धन"),
    (_dev_word(r"बृंदावन"), "वृंदावन"),
    (_dev_word(r"द्वारिका"), "द्वारका"),
    # Goddesses, Hanuman folklore & scripture terms
    (_dev_word(r"दुर्गे"), "दुर्गा"),
    (_dev_word(r"सरस्वति"), "सरस्वती"),
    (_dev_word(r"प्रहलाद"), "प्रह्लाद"),
    (_dev_word(r"मार्कण्डेय"), "मार्कंडेय"),
    (_dev_word(r"सुन्दरकाण्ड|सुन्दरकांड|सुंदरकाण्ड"), "सुंदरकांड"),
    (_dev_word(r"किष्किन्धा|किशकिंधा"), "किष्किंधा"),
    (_dev_word(r"अरण्यकाण्ड"), "अरण्यकांड"),
    (_dev_word(r"युद्धकाण्ड"), "युद्धकांड"),
    (_dev_word(r"रामचरित मानस"), "रामचरितमानस"),
    (_dev_word(r"दुर्गासप्तशती"), "दुर्गा सप्तशती"),
)


def proofread_devanagari(text: str) -> str:
    """Correct common Hindi/Devanagari misspellings of sacred character names, deities, and places."""
    if not text:
        return text
    for pat, repl in CANONICAL_DEV_CORRECTIONS:
        text = pat.sub(repl, text)
    return text
