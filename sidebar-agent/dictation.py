"""Types what the user says into the window they were working in."""

import re
import time

import screen


STOP = re.compile(r"(बस|बस करो|रुको|रुक जाओ|रुकिए|टाइपिंग बंद( करो)?|stop)", re.IGNORECASE)


def wants_to_stop(text: str) -> bool:
    return bool(STOP.fullmatch(text.strip(" ।.,!?\n")))


def dictate(voice, window: screen.Window | None, emit, cancelled) -> None:
    """Listens and types, sentence by sentence, until silence, "बस" or the stop button."""
    typed = False
    while not cancelled():
        text = voice.listen(lambda status: emit("status", status), cancelled).strip()
        if cancelled():
            return
        if not text or wants_to_stop(text):
            if typed or text:
                emit("info", "टाइप करना बंद किया।")
            else:
                emit("info", "कुछ सुनाई नहीं दिया। माइक जाँचें और दोबारा दबाएँ।")
            return
        window = screen.current_window() or window
        if window is None:
            raise screen.ScreenError("पहले उस जगह क्लिक करें जहाँ लिखना है, फिर ⌨ दबाएँ।")
        screen.activate(window)
        time.sleep(0.2)
        try:
            screen.Reader(window).check_text_box()
        except screen.ScreenError as error:
            message = "पासवर्ड आपको खुद लिखना होगा।" if "password" in str(error) else NOT_A_BOX
            emit("info", f"सुना: {text}")
            raise screen.ScreenError(message) from error
        screen.type_text(window, " ".join(text.split()) + " ", cancelled)
        emit("info", f"⌨ {text}")
        typed = True


NOT_A_BOX = "कर्सर लिखने वाली जगह में नहीं है। वहाँ क्लिक करें, फिर ⌨ दबाएँ।"
