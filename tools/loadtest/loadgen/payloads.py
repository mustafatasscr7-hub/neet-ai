"""Builds /chat request bodies for the three traffic shapes the load test mixes: plain text
(70%), a fresh image attachment (20%), a fresh small PDF attachment (10%). Every body sets
skip_cache=True (so the shared answer cache, whose exact row shape this harness doesn't model,
is never consulted -- see _answer_cache_skip_reason in server.py) and personalize=True (exercised
against the fake Supabase's generic empty-table fallback, cheap and harmless).
"""
import base64
import io
import random

TEXT_QUESTIONS = [
    "What is Newton's second law of motion?",
    "Define molarity and molality with examples.",
    "What is the difference between mitosis and meiosis?",
    "State Ohm's law.",
    "What is the IUPAC name of CH3-CH2-OH?",
    "Explain the mechanism of human blood circulation and the role of the SA node in the cardiac cycle.",
    "Describe the process of double fertilisation in angiosperms and its significance.",
    "Explain Mendel's law of segregation with a suitable example.",
    "What is the mechanism of oxidative phosphorylation in the electron transport chain?",
    "Explain the structure and function of the nephron in human excretion.",
    "What is the SI unit of capacitance?",
    "Define osmosis and give one real-life example.",
]

IMAGE_CAPTIONS = [
    "What is shown in this image? Please solve it.",
    "Can you explain this diagram?",
    "Solve this question from the photo.",
]


def _build_fake_jpeg_b64() -> str:
    from PIL import Image
    img = Image.new("RGB", (480, 360), color=(220, 220, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _build_fake_pdf_b64() -> str:
    import fitz  # PyMuPDF -- same library server.py's own _decode_pdf_and_count_pages uses
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Loadtest sample PDF page for the /chat load test.")
    pdf_bytes = doc.tobytes()
    doc.close()
    return base64.b64encode(pdf_bytes).decode("ascii")


_FAKE_JPEG_B64 = None
_FAKE_PDF_B64 = None


def _jpeg_b64() -> str:
    global _FAKE_JPEG_B64
    if _FAKE_JPEG_B64 is None:
        _FAKE_JPEG_B64 = _build_fake_jpeg_b64()
    return _FAKE_JPEG_B64


def _pdf_b64() -> str:
    global _FAKE_PDF_B64
    if _FAKE_PDF_B64 is None:
        _FAKE_PDF_B64 = _build_fake_pdf_b64()
    return _FAKE_PDF_B64


def pick_kind(rng: random.Random) -> str:
    r = rng.random()
    if r < 0.70:
        return "text"
    if r < 0.90:
        return "image"
    return "pdf"


def build_body(kind: str, rng: random.Random) -> dict:
    base = {
        "answer_style": "detailed",
        "student_name": "",
        "history": [],
        "language": "en",
        "personalize": True,
        "key_points": True,
        "skip_cache": True,
        "running_summary": "",
        "dropped_question": "",
        "dropped_answer": "",
    }
    if kind == "image":
        base["text"] = rng.choice(IMAGE_CAPTIONS)
        base["images"] = [{"data": _jpeg_b64(), "media_type": "image/jpeg"}]
        return base
    if kind == "pdf":
        base["text"] = rng.choice(IMAGE_CAPTIONS)
        base["pdf"] = _pdf_b64()
        base["pdf_name"] = "sample.pdf"
        return base
    base["text"] = rng.choice(TEXT_QUESTIONS)
    return base
