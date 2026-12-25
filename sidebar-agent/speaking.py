"""Text to speech: the Piper Hindi voice, run directly on Microsoft's onnxruntime.

Piper normally turns text into sounds with espeak, whose Windows library is unsigned and may be
blocked by Smart App Control. Hindi is written almost as it is spoken, so that is done here.
"""

import json
import re
import unicodedata
from pathlib import Path

import numpy as np
import onnxruntime


CONSONANTS = dict(
    pair.split(":")
    for pair in (
        "क:k ख:kʰ ग:ɡ घ:ɡʰ ङ:ŋ च:c छ:cʰ ज:ɟ झ:ɟʰ ञ:ɲ ट:ʈ ठ:ʈʰ ड:ɖ ढ:ɖʰ ण:ɳ त:t थ:tʰ द:d ध:dʰ न:n "
        "प:p फ:pʰ ब:b भ:bʰ म:m य:j र:ɾ ल:l ळ:l व:ʋ श:ʃ ष:ʃ स:s ह:h"
    ).split()
)
WITH_DOT = {"क": "k", "ख": "x", "ग": "ɣ", "ज": "z", "फ": "f", "ड": "r.", "ढ": "r.ʰ"}
VOWELS = {
    **{"अ": "ə", "आ": "aː", "इ": "ɪ", "ई": "iː", "उ": "ʊ", "ऊ": "uː", "ऋ": "ɾɪ", "ए": "eː"},
    **{"ऐ": "ɛː", "ओ": "oː", "औ": "ɔː", "ऑ": "ɔː", "ऍ": "æ"},
}
SIGNS = {
    **{"ा": "aː", "ि": "ɪ", "ी": "iː", "ु": "ʊ", "ू": "uː", "ृ": "ɾɪ", "े": "eː", "ै": "ɛː"},
    **{"ो": "oː", "ौ": "ɔː", "ॉ": "ɔː", "ॅ": "æ"},
}
DOT, HALF, NASAL_DOT, NASAL_MOON, BREATH = "़", "्", "ं", "ँ", "ः"
NASALS = {"k": "ŋ", "ɡ": "ŋ", "c": "n", "ɟ": "n", "ʈ": "ɳ", "ɖ": "ɳ", "p": "m", "b": "m", "m": "m"}
LETTERS = dict(
    pair.split(":")
    for pair in (
        "a:ए b:बी c:सी d:डी e:ई f:एफ़ g:जी h:एच i:आई j:जे k:के l:एल m:एम n:एन o:ओ p:पी q:क्यू r:आर "
        "s:एस t:टी u:यू v:वी w:डब्ल्यू x:एक्स y:वाई z:ज़ेड"
    ).split()
)
ENGLISH = dict(
    pair.split(":")
    for pair in (
        "notepad:नोटपैड desktop:डेस्कटॉप downloads:डाउनलोड्स documents:डॉक्यूमेंट्स pictures:पिक्चर्स "
        "chrome:क्रोम google:गूगल gmail:जीमेल whatsapp:व्हाट्सऐप youtube:यूट्यूब instagram:इंस्टाग्राम "
        "facebook:फ़ेसबुक windows:विंडोज़ word:वर्ड excel:एक्सेल file:फ़ाइल folder:फ़ोल्डर email:ईमेल "
        "ok:ओके bitcoin:बिटकॉइन bot:बॉट"
    ).split()
)
SOUNDS = [
    *("sh:श", "ch:च", "th:थ", "ph:फ़", "ck:क", "ee:ी", "oo:ू", "ai:े", "ou:ाउ", "ow:ाउ"),
    *("a:ै", "b:ब", "c:क", "d:ड", "e:े", "f:फ़", "g:ग", "h:ह", "i:ि", "j:ज", "k:क", "l:ल"),
    *("m:म", "n:न", "o:ो", "p:प", "q:क", "r:र", "s:स", "t:ट", "u:ु", "v:व", "w:व", "x:क्स"),
    *("y:य", "z:ज़"),
]
NUMBERS = (
    "शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस "
    "बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस "
    "पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चौवालीस पैंतालीस छियालीस "
    "सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ "
    "इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर "
    "पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्यासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी "
    "अट्ठासी नवासी नब्बे इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे"
).split()


def number_words(number: int) -> str:
    words = []
    for size, name in ((10**7, "करोड़"), (10**5, "लाख"), (1000, "हज़ार"), (100, "सौ")):
        if number >= size:
            words += [number_words(number // size), name]
            number %= size
    if number or not words:
        words.append(NUMBERS[number])
    return " ".join(words)


def _say_number(match: re.Match) -> str:
    whole, _, fraction = match.group().replace(",", "").partition(".")
    digits = len(whole) > 9 or (len(whole) > 1 and whole[0] == "0")
    text = " ".join(NUMBERS[int(d)] for d in whole) if digits else number_words(int(whole))
    if fraction:
        text += " दशमलव " + " ".join(NUMBERS[int(d)] for d in fraction)
    return f" {text} "


def _say_latin(match: re.Match) -> str:
    word = match.group()
    if word.lower() in ENGLISH:
        return ENGLISH[word.lower()]
    if len(word) == 1 or (word.isupper() and len(word) < 6):
        return " ".join(LETTERS[letter] for letter in word.lower())
    spelled = word.lower()
    if len(spelled) > 3 and spelled.endswith("e"):
        spelled = spelled[:-1]
    for pair in SOUNDS:
        latin, hindi = pair.split(":")
        spelled = spelled.replace(latin, hindi)
    vowels = {sign: next(v for v, s in VOWELS.items() if s == SIGNS[sign]) for sign in SIGNS}
    # A vowel sign needs a consonant before it; otherwise the full letter is used.
    return re.sub(r"(^|[ािीुूेैोौ])([ािीुूेैोौ])", lambda m: m.group(1) + vowels[m.group(2)], spelled)


def to_hindi(text: str) -> str:
    text = text.translate({ord("०") + i: str(i) for i in range(10)})
    text = re.sub(r"₹\s*([\d,.]*\d)", r"\1 रुपये", text).replace("%", " प्रतिशत ")
    text = re.sub(r"\d[\d,]*(\.\d+)?", _say_number, text)
    return re.sub(r"[A-Za-z]+", _say_latin, text)


def _letters(word: str) -> list[list[str]]:
    """Pairs of [consonant sound, vowel sound]; the vowel "ə" may still be dropped."""
    sounds: list[list[str]] = []
    word = unicodedata.normalize("NFD", word).replace("ज्ञ", "ग्य")
    for letter in word:
        if letter in CONSONANTS:
            sounds.append([CONSONANTS[letter], "ə"])
            last = letter
        elif letter == DOT and sounds:
            sounds[-1][0] = WITH_DOT.get(last, sounds[-1][0])
        elif letter in VOWELS:
            sounds.append(["", VOWELS[letter]])
        elif letter in SIGNS and sounds:
            sounds[-1][1] = SIGNS[letter]
        elif letter == HALF and sounds:
            sounds[-1][1] = ""
        elif letter in (NASAL_DOT, NASAL_MOON) and sounds:
            sounds[-1][1] += "~"
        elif letter == BREATH and sounds:
            sounds.append(["h", ""])
    return sounds


def _drop_silent(sounds: list[list[str]]) -> None:
    """The unwritten "a" is not spoken at the end of a word, nor between two open syllables."""
    if len(sounds) > 1 and sounds[-1][1] == "ə" and (sounds[-2][1] or sounds[-1][0] not in "jɾʋ"):
        sounds[-1][1] = ""
    for i in range(len(sounds) - 2, 0, -1):
        before, after = sounds[i - 1][1], sounds[i + 1]
        if sounds[i][1] == "ə" and sounds[i][0] and before and after[0] and after[1]:
            sounds[i][1] = ""


def _stressed(sounds: list[list[str]]) -> int:
    spoken = [i for i, (_, vowel) in enumerate(sounds) if vowel]
    long = [i for i in spoken[:-1] if "ː" in sounds[i][1]]
    if long:
        return long[-1]
    if len(spoken) > 1 and sounds[-1][1] == "" and "ː" in sounds[spoken[-1]][1]:
        return spoken[-1]
    return spoken[0] if spoken else -1


def word_sounds(word: str) -> str:
    sounds = _letters(word)
    _drop_silent(sounds)
    stress = _stressed(sounds)
    result = ""
    for i, (consonant, vowel) in enumerate(sounds):
        after = sounds[i + 1][0] if i + 1 < len(sounds) else ""
        if i and consonant and sounds[i - 1][1] == "" and sounds[i - 1][0][:1] == consonant[:1]:
            result = result.removesuffix(sounds[i - 1][0])
            consonant = consonant[0] + "ː" + consonant[1:]
        nasal = ""
        if vowel.endswith("~"):
            vowel = vowel[:-1]
            if after and after not in "hʋjɾlsʃ":
                nasal = NASALS.get(after[0], "n")
            else:
                vowel = vowel[:1] + "\u0303" + vowel[1:]
                if i == len(sounds) - 1 and vowel[0] in "iuɛ":
                    vowel = vowel.removesuffix("ː")
        if i == stress:
            vowel = "ˈ" + ("ʌ" + vowel[1:] if vowel[0] == "ə" else vowel)
        result += consonant + vowel + nasal
    return result


def to_sounds(text: str) -> str:
    words = re.findall(r"[\u0900-\u0963\u0970-\u097f]+|[,;:.?!।\-]", to_hindi(text))
    result = ""
    for word in words:
        if word in ",;:.?!।-":
            result += {"।": ".", "-": ",", ";": ",", ":": ","}.get(word, word)
        else:
            result += (" " if result else "") + word_sounds(word)
    return result


class Speaking:
    def __init__(self, folder: Path):
        model = next(folder.glob("*.onnx"))
        settings = json.loads(Path(f"{model}.json").read_text(encoding="utf-8"))
        self.ids = settings["phoneme_id_map"]
        self.rate = settings["audio"]["sample_rate"]
        self.session = onnxruntime.InferenceSession(str(model), providers=["CPUExecutionProvider"])

    def speak(self, text: str) -> np.ndarray:
        """16-bit samples."""
        ids = [*self.ids["^"], *self.ids["_"]]
        for sound in to_sounds(text):
            if sound in self.ids:
                ids += [*self.ids[sound], *self.ids["_"]]
        ids += self.ids["$"]
        audio = self.session.run(
            None,
            {
                "input": np.array([ids], np.int64),
                "input_lengths": np.array([len(ids)], np.int64),
                "scales": np.array([0.667, 1.0, 0.8], np.float32),
            },
        )[0].squeeze()
        return (audio / max(0.01, float(np.abs(audio).max())) * 30000).astype(np.int16)
