"""Java technical pronunciation lexicon for TTS.

Applied ONLY to text sent to speech synthesis; `.srt` captions and on-screen code stay exact.
"""
from __future__ import annotations

import re

# Ordered so longer/more specific tokens replace before shorter prefixes.
JAVA_PRONUNCIATION_RULES: tuple[tuple[str, str], ...] = (
    (r"\binstanceof\b", "instance of"),
    (r"\bjavac\b", "java C"),
    (r"\bjavadoc\b", "java doc"),
    (r"\bjshell\b", "J shell"),
    (r"\bjdeprscan\b", "J dep scan"),
    (r"\bScopedValue\b", "Scoped Value"),
    (r"\bThreadLocal\b", "Thread Local"),
    (r"\bCompletableFuture\b", "Completable Future"),
    (r"\bHttpClient\b", "H T T P Client"),
    (r"\bHttpURLConnection\b", "H T T P U R L Connection"),
    (r"\bSequencedCollection\b", "Sequenced Collection"),
    (r"\bSequencedSet\b", "Sequenced Set"),
    (r"\bSequencedMap\b", "Sequenced Map"),
    (r"\bHTTP/3\b", "H T T P 3"),
    (r"\bHTTP/2\b", "H T T P 2"),
    (r"\bTLS 1\.3\b", "T L S 1 point 3"),
    (r"\bNIO\.2\b", "N I O 2"),
    (r"\bAOT\b", "A O T"),
    (r"\bJEP\b", "J E P"),
    (r"\bJEPs\b", "J E Ps"),
    (r"\bJDK\b", "J D K"),
    (r"\bJVM\b", "J V M"),
    (r"\bJFR\b", "J F R"),
    (r"\bZGC\b", "Z G C"),
    (r"\bG1\b", "G 1"),
    (r"\bGC\b", "G C"),
    (r"\bKDF\b", "K D F"),
    (r"\bHKDF\b", "H K D F"),
    (r"\bPEM\b", "P E M"),
    (r"\bLTS\b", "L T S"),
    (r"\bAPI\b", "A P I"),
    (r"\bAPIs\b", "A P Is"),
    (r"\bCLI\b", "C L I"),
    (r"\bDTO\b", "D T O"),
    (r"\bDTOs\b", "D T Os"),
    (r"\bPOJO\b", "poe-joe"),
    (r"\bPOJOs\b", "poe-joes"),
    (r"\bSIMD\b", "sim-dee"),
    (r"\bPII\b", "P I I"),
    (r"\bRSS\b", "R S S"),
    (r"\bAST\b", "A S T"),
    (r"\bASTs\b", "A S Ts"),
    (r"\bjar\b", "jar"),
    (r"\bJAR\b", "jar"),
    (r"\bJARs\b", "jars"),
    (r"--enable-preview", "dash dash enable preview"),
    (r"--add-modules", "dash dash add modules"),
    (r"-XX:AOTCacheOutput", "dash X X A O T Cache Output"),
)

_COMPILED = tuple((re.compile(pat), repl) for pat, repl in JAVA_PRONUNCIATION_RULES)


def normalize_for_tts(text: str, extra_rules: dict[str, str] | None = None) -> str:
    """Rewrite technical Java tokens into TTS-friendly spoken forms without changing SRT text."""
    out = text
    for pattern, replacement in _COMPILED:
        out = pattern.sub(replacement, out)
    if extra_rules:
        for term, spoken in extra_rules.items():
            out = re.sub(rf"\b{re.escape(term)}\b", spoken, out)
    return out
