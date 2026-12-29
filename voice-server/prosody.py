"""How each sentence is spoken: the mood of what it says (excited, curious, serious, calm, warm), turned into the
voice model's expressiveness and pace, and a natural pause after it. The same rules as the studio's
app/services/voice_mood.py (used there for ElevenLabs), kept in step by hand.

A sentence that ends in "!" or says "wow", "amazing", "वाह", "शानदार" is spoken livelier and a little faster; a
question with a rising, curious lift; a warning ("careful", "गलती", "ध्यान रखिए") slower and firmer; a long
explanation calmer; greetings and goodbyes warm. Everything else in her normal voice.
"""
from __future__ import annotations

import re

EXCITED = re.compile(r"\b(wow|amazing|awesome|fantastic|incredible|brilliant|great job|well done|congratulations|let'?s go|"
                     r"let'?s get started|yay|super|exciting|love it)\b|वाह|शानदार|बढ़िया|कमाल|ज़बरदस्त|जबरदस्त|बधाई|"
                     r"चलिए शुरू|मज़ा", re.I)
SERIOUS = re.compile(r"\b(careful|warning|never|mistake|danger|important|remember|note that|don'?t forget|avoid|"
                     r"security|risk)\b|ध्यान|सावधान|गलती|ग़लती|ज़रूरी|जरूरी|याद रखि|कभी नहीं|खतरा", re.I)
WARM = re.compile(r"\b(hello|hi everyone|welcome|thank you|thanks|see you|bye|good morning|good evening)\b|नमस्ते|"
                  r"धन्यवाद|स्वागत|मिलते हैं|शुक्रिया", re.I)

# expressiveness change, pace change (Chatterbox cfg_weight), pause after (s)
MOODS = {
    "excited": (+0.30, -0.20, 0.20),
    "curious": (+0.15, -0.05, 0.32),
    "warm": (+0.10, 0.00, 0.26),
    "serious": (-0.10, +0.10, 0.34),
    "calm": (-0.12, 0.00, 0.26),
    "normal": (0.00, 0.00, 0.22),
}


def mood(sentence: str) -> str:
    s = sentence.strip()
    if not s:
        return "normal"
    if SERIOUS.search(s) and not s.endswith("?"):
        return "serious"
    if s.endswith("!") or EXCITED.search(s):
        return "excited"
    if s.endswith("?"):
        return "curious"
    if WARM.search(s):
        return "warm"
    if len(s.split()) > 22:
        return "calm"
    return "normal"


def params(m: str, exaggeration: float, cfg_weight: float) -> tuple[float, float, float]:
    de, dc, pause = MOODS.get(m, MOODS["normal"])
    return (round(min(1.1, max(0.25, exaggeration + de)), 2), round(min(0.8, max(0.15, cfg_weight + dc)), 2), pause)
