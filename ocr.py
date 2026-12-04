from dataclasses import dataclass
from difflib import SequenceMatcher
from io import BytesIO
import os
import re
import subprocess
from threading import Lock
from unicodedata import normalize

import cv2
import numpy as np
from PIL import Image, ImageOps
from rapidocr_onnxruntime import RapidOCR

if os.name == "nt":
    from winocr import recognize_pil_sync


CODE = re.compile(r"\b(\d{2})\s*[.,]\s*(\d{2})\s*[.,]\s*(\d{2})\s*[.,]\s*(\d{4}[A-Z]?)\b", re.I)
VPN = re.compile(r"20(?:26|27)\s*[-–—]\s*\d+(?:\s*[-–—]\s*\d+)+")
IMAGE_FORMATS = ("JPEG", "PNG", "BMP", "TIFF")
LAYOUT = {
    "header": (.69, .007, .991, .145),
    "vpn": (.70, .055, .991, .093),
    "vpn_colored": (.70, .052, .997, .094),
    "footer": (.012, .947, .776, .980),
    "footer_tight": (.014, .951, .770, .975),
    "footer_wide": (.012, .905, .776, .985),
}
MIN_DESCRIPTION_SCORE = .76
ENGINE_LOCK = Lock()


@dataclass(frozen=True)
class Reading:
    text: str
    score: float
    x: float = 0
    y: float = 0


class SheetReader:
    def __init__(self):
        self.engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)

    def read(self, data, filename, review=False):
        with Image.open(BytesIO(data), formats=IMAGE_FORMATS) as source:
            if source.width * source.height > 24_000_000:
                raise ValueError("Formato ou dimensões fora do limite.")
            image = np.asarray(ImageOps.exif_transpose(source).convert("RGB"))
        if min(image.shape[:2]) < 140:
            raise ValueError("Imagem pequena demais para ler a ficha.")
        with ENGINE_LOCK:
            return self.read_fields(image, filename, review)

    def read_fields(self, image, filename, review=False):
        header = crop(image, LAYOUT["header"])
        vpn_area = crop(image, LAYOUT["vpn"])
        neutral_header = np.max(header, axis=2)
        h1 = self.rapid(neutral_header)
        h2 = self.rapid(header)
        code_options = {normalize_code(item.text) for item in h1 + h2 if item.y < .42}
        code_options.discard("")
        file_code = normalize_code(re.sub(r"\.[^.]+$", "", filename), full=True)

        if file_code in code_options:
            code = file_code
        elif not file_code and len(code_options) == 1:
            code = next(iter(code_options))
        else:
            code = ""
        if review and not code:
            tight = crop(image, (.74, .009, .995, .063))
            readings = self.rapid(tight) + [self.secondary(tight)]
            readings += [item for item in h1 + h2 if item.y < .42]
            code = reviewed_code(readings, file_code)

        # Decide from the pixels before OCR. A recognizer can emit letters
        # even for a clean white field, which is a valid empty value.
        # The large product code can leave a few pixels at the very top.
        # Keep colored text there, but do not read those dark fragments as VPN.
        inner_field = crop(image, (.70, .060, .991, .093))
        tint = np.ptp(vpn_area, axis=2)
        empty_vpn = blank_field(vpn_area) or (blank_field(inner_field) and np.count_nonzero(tint > 28) <= 2)
        vpn = "" if empty_vpn else self.read_vpn(image, vpn_area, h2)
        description = self.description(image)
        fields = {"code": code, "vpn": vpn, "description": description}
        fields["missing"] = [
            name for key, name in (
                ("code", "Código"), ("description", "Descrição")
            ) if not fields[key]
        ]
        if not vpn and not empty_vpn:
            fields["missing"].append("VPN")
        return fields

    def read_vpn(self, image, vpn_area, header_readings):
        # A red isolate avoids nearby product numbers and blue annotations.
        red, green, blue = vpn_area.astype(np.int16).transpose(2, 0, 1)
        is_red = (red - green > 28) & (red - blue > 28)
        red_text = np.where(is_red, 0, 255).astype(np.uint8)
        red_readings = self.rapid(red_text)
        raw_readings = self.rapid(vpn_area) + [row for row in header_readings if .35 <= row.y <= .62]
        field_readings = red_readings + raw_readings
        vpn = agreed(red_readings, raw_readings, normalize_vpn)
        has_words = any(re.search(r"[^\W\d_]{2,}", row.text) for row in field_readings if row.score >= .76)
        if not vpn or has_words:
            native = self.secondary(vpn_area)
            if has_words or not normalize_vpn(native.text):
                label = self.vpn_label(vpn_area, field_readings, native)
                # A full-color pass may join words that the red mask separates.
                for red_reading in red_readings:
                    compact = "".join(label_key(red_reading.text).split())
                    if (red_reading.score >= .76 and " " in red_reading.text.strip()
                            and not normalize_vpn(red_reading.text)
                            and any(other.score >= .76 and "".join(label_key(other.text).split()) == compact
                                    for other in raw_readings + [native])):
                        label = " ".join(red_reading.text.split())
                        break
                if label:
                    vpn = label
            if not vpn:
                fallback = [native, self.secondary(red_text)]
                vpn = agreed(fallback, field_readings, normalize_vpn)
            if not vpn:
                vpn = self.colored_label(crop(image, LAYOUT["vpn_colored"]))
        return vpn

    def vpn_label(self, area, raw_readings, native):
        red, green, blue = area.astype(np.int16).transpose(2, 0, 1)
        cyan = np.where((blue - red > 35) & (green - red > 35), 0, 255).astype(np.uint8)
        readings = [native, *self.rapid(cyan), *raw_readings]
        candidates = [
            Reading(" ".join(row.text.split()), row.score)
            for row in readings if row.score >= .76 and re.search(r"\w", row.text)
            and not normalize_code(row.text) and not normalize_vpn(row.text)
        ]
        ordered = sorted(candidates, key=lambda row: row.score, reverse=True)
        native_text = " ".join(native.text.split())
        for candidate in ordered:
            key = label_key(candidate.text)
            if sum(label_key(row.text) == key for row in ordered) >= 2:
                return native_text if label_key(native_text) == key else candidate.text
        if len(ordered) == 1 and (ordered[0].text == native_text or ordered[0].score >= .90):
            return ordered[0].text
        return ""

    def colored_label(self, area):
        red, green, blue = area.astype(np.int16).transpose(2, 0, 1)
        color_mask = (blue - red > 35) & (green - red > 35)
        ys, xs = np.nonzero(color_mask)
        if len(xs) < 20:
            return ""
        left, right = max(0, xs.min() - 15), min(area.shape[1], xs.max() + 6)
        top, bottom = max(0, ys.min() - 5), min(area.shape[0], ys.max() + 6)
        contrast = (255 - np.clip((green - red) * 2, 0, 255)).astype(np.uint8)
        readings = []
        for variant in (area, contrast):
            content = variant[top:bottom, left:right]
            padded = cv2.copyMakeBorder(content, 18, 18, 22, 22, cv2.BORDER_CONSTANT,
                                        value=(255, 255, 255))
            found = self.rapid(padded)
            if len(found) == 1 and found[0].score >= .78:
                readings.append(found[0].text.strip())
        if len(readings) == 2 and label_key(readings[0]) == label_key(readings[1]):
            return readings[0]
        return ""

    def description(self, image):
        band = footer_band(image)
        if band is not None:
            cropped = trim_footer_width(band)
            anchored = clean_descriptions(self.rapid(cropped) + self.rapid(band))
            if anchored and anchored[0].text.count(" / ") < 2 and cropped.shape[0] > 18:
                inset = max(2, round(cropped.shape[0] * .11))
                outer_width = max(cropped.shape[1], round(band.shape[1] * .57))
                inner = band[inset:-inset, :outer_width]
                anchored = clean_descriptions(anchored + self.rapid(inner) + self.rapid(np.max(inner, axis=2)))
            if anchored:
                native = self.secondary(cropped).text
                if strip_accents(native) != native and cropped.shape[0] > 18:
                    inset = max(2, round(cropped.shape[0] * .08))
                    second = self.secondary(cropped[inset:-inset]).text
                    return restore_accents(anchored[0].text, native, second)
                return anchored[0].text

        footer = crop(image, LAYOUT["footer"])
        variants = self.rapid(footer) + self.rapid(np.max(footer, axis=2))
        candidates = clean_descriptions(variants)
        if not candidates:
            # Search lower text lines by position when the footer shifts vertically.
            wide = crop(image, LAYOUT["footer_wide"])
            for line_image in footer_lines(wide):
                line_candidates = self.rapid(line_image)
                if not line_candidates:
                    line_candidates = [self.secondary(line_image)]
                candidates = clean_descriptions(line_candidates)
                if candidates:
                    break
        if not candidates:
            return ""
        tight = crop(image, LAYOUT["footer_tight"])
        second = self.rapid(tight)
        native = self.secondary(np.max(footer, axis=2))
        return corroborate_words(candidates[0].text, second, native.text)

    def rapid(self, image):
        prepared = prepare(image)
        bgr = cv2.cvtColor(prepared, cv2.COLOR_GRAY2BGR if prepared.ndim == 2 else cv2.COLOR_RGB2BGR)
        raw, _ = self.engine(bgr, use_cls=False)
        return [
            Reading(text, float(score), box[0][0] / bgr.shape[1],
                    (sum(point[1] for point in box) / len(box) - 12) / (bgr.shape[0] - 24))
            for box, text, score in (raw or [])
        ]

    @staticmethod
    def secondary(image):
        prepared = Image.fromarray(prepare(image))
        if os.name == "nt":
            text = recognize_pil_sync(prepared, "pt-BR")["text"]
        else:
            buffer = BytesIO()
            prepared.save(buffer, format="PNG")
            try:
                result = subprocess.run(
                    ["tesseract", "stdin", "stdout", "-l", "por", "--psm", "7", "--dpi", "150"],
                    input=buffer.getvalue(), capture_output=True, check=True, timeout=12,
                )
            except (OSError, subprocess.SubprocessError) as error:
                print(f"Segunda leitura do OCR indisponível ({type(error).__name__}).", flush=True)
                return Reading("", 0)
            text = result.stdout.decode("utf-8", errors="replace").strip()
        return Reading(text, .77)


def crop(image, rect):
    height, width = image.shape[:2]
    left, top, right, bottom = rect
    return image[round(top * height):round(bottom * height), round(left * width):round(right * width)]


def prepare(image):
    scale = min(3, 1800 / image.shape[1])
    enlarged = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return cv2.copyMakeBorder(enlarged, 12, 12, 16, 16, cv2.BORDER_CONSTANT, value=(255, 255, 255))


def blank_field(image):
    background = int(np.median(image))
    differences = np.max(np.abs(image.astype(np.int16) - background), axis=2)
    # Allow up to two stray pixels without interpreting visible strokes as blank.
    return background >= 235 and np.count_nonzero(differences > 12) <= 2


def reviewed_code(readings, filename_code):
    texts = [re.sub(r"\s+", "", item.text) for item in readings if item.score >= .72]
    options = {normalize_code(text, full=True) for text in texts}
    options.discard("")
    if filename_code in options or (not filename_code and len(options) == 1):
        return filename_code or next(iter(options))
    if filename_code.endswith("I") and not (options - {filename_code[:-1] + "L"}):
        # Some typefaces render I almost identically to lowercase l or 1.
        # Require the entire numeric reference and the ambiguous final glyph.
        aliases = {filename_code[:-1] + suffix for suffix in ("l", "1")}
        if aliases.intersection(texts):
            return filename_code
    return ""


def normalize_code(text, full=False):
    match = CODE.fullmatch(text.strip()) if full else CODE.search(text)
    return ".".join(match.groups()).upper() if match else ""


def normalize_vpn(text):
    match = VPN.fullmatch(text.strip())
    return re.sub(r"\s+", "", match[0]).replace("–", "-").replace("—", "-") if match else ""


def label_key(text):
    return re.sub(r"\s*[-–—]\s*", "-", text.casefold())


def agreed(first, second, parse):
    values = [{parse(item.text) for item in group if item.score >= .72} - {""} for group in (first, second)]
    common = values[0] & values[1]
    if len(common) == 1:
        return common.pop()
    combined = values[0] | values[1]
    return combined.pop() if len(combined) == 1 else ""


def footer_lines(image):
    gray = np.max(image, axis=2)
    band = gray[:, :round(gray.shape[1] * .66)] < 165
    coverage = band.mean(axis=1)
    rows = (coverage >= .017) & (coverage < .62)
    changes = np.flatnonzero(np.diff(np.r_[False, rows, False]))
    for start, end in reversed(list(zip(changes[::2], changes[1::2]))):
        if end - start >= max(3, round(image.shape[0] * .05)):
            yield image[max(0, start - 2):min(len(image), end + 3)]


def footer_band(image):
    height, width = image.shape[:2]
    start = round(.90 * height)
    strip = np.max(image[start:, round(.02 * width):round(.95 * width)], axis=2)
    rule = (strip < 205).mean(axis=1) > .74
    marks = np.flatnonzero(np.diff(np.r_[False, rule, False])) + start
    for top, bottom in reversed(list(zip(marks[1::2], marks[2::2]))):
        if .02 * height <= bottom - top <= .065 * height and bottom >= .97 * height:
            return image[top:bottom, round(.008 * width):round(.76 * width)]
    return None


def trim_footer_width(band):
    dark = np.max(band, axis=2) < 160
    columns = np.flatnonzero(dark.sum(axis=0) >= max(2, round(.05 * band.shape[0])))
    if columns.size == 0:
        return band
    width = min(band.shape[1], columns[-1] + max(14, round(.09 * band.shape[1])))
    return band[:, :width]


def clean_descriptions(readings):
    candidates = []
    for reading in readings:
        text = normalize("NFC", " ".join(reading.text.strip(" []").split()))
        text = re.sub(r"\s*/\s*", " / ", text)
        text = re.sub(r"(?<=\d)\s*ao\s*(?=\d)", " ao ", text, flags=re.I)
        text = re.sub(r"(?<= / )([A-Z]{1,3})\s*ao\s*(?=[A-Z]{1,3}$)", r"\1 ao ", text)
        text = re.sub(r"\b([A-Z])\.(?=\d)", r"\1. ", text)
        text = re.sub(r"\b(?:[PMGX]{1,3} / ){2,}[PMGX]{1,3}$", lambda match: match[0].replace(" ", ""), text)
        if (reading.score < MIN_DESCRIPTION_SCORE or len(text) < 10 or sum(ch.isalpha() for ch in text) < 6
                or re.match(r"^(?:altera[cç][aã]o|estilo)\b", text, re.I)
                or re.search(r"\bestilo\s*:", text, re.I) or reading.x > .22):
            continue
        candidates.append(Reading(text, reading.score))
    return sorted(candidates, key=lambda item: item.score + .045 * min(2, item.text.count(" / ")), reverse=True)


def strip_accents(text):
    return re.sub(r"[\u0300-\u036f]", "", normalize("NFD", text))


def restore_accents(text, *readings):
    words = [set(re.findall(r"[^\W\d_]+", normalize("NFC", reading))) for reading in readings]
    common = set.intersection(*words)
    accents = {}
    for word in common:
        plain = strip_accents(word)
        if plain != word:
            accents.setdefault(plain, []).append(word)

    def replace(match):
        options = accents.get(match[0], [])
        return options[0] if len(options) == 1 else match[0]

    return re.sub(r"[^\W\d_]+", replace, text)


def corroborate_words(text, rapid_readings, windows_text):
    # Change a single token only when both independent reads agree in context.
    tokens = list(re.finditer(r"[^\W\d_]+", text))
    rapid = [re.findall(r"[^\W\d_]+", row.text.casefold()) for row in rapid_readings if row.score >= .76]
    windows = re.findall(r"[^\W\d_]+", windows_text.casefold())

    def neighbors(words, before, after):
        return {word for left, word, right in zip(words, words[1:], words[2:]) if left == before and right == after}

    for before, current, after in reversed(list(zip(tokens, tokens[1:], tokens[2:]))):
        left, word, right = (token[0].casefold() for token in (before, current, after))
        options = neighbors(windows, left, right) & set().union(*(neighbors(row, left, right) for row in rapid))
        if len(options) != 1 or word in options or len(word) < 4:
            continue
        replacement = options.pop()
        if SequenceMatcher(None, word, replacement).ratio() >= .65:
            if current[0].isupper():
                replacement = replacement.upper()
            elif current[0][0].isupper():
                replacement = replacement.capitalize()
            text = text[:current.start()] + replacement + text[current.end():]
    return text
