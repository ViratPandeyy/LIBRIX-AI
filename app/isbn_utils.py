import re


def isbn_variants(value: str) -> set[str]:
    """Return comparable ISBN-10/ISBN-13 forms for typed values or EAN scans."""
    raw = re.sub(r"[^0-9Xx]", "", value or "").upper()
    variants = {raw} if len(raw) in (10, 13) else set()

    if len(raw) == 10:
        body = "978" + raw[:9]
        total = sum(int(digit) * (1 if index % 2 == 0 else 3)
                    for index, digit in enumerate(body))
        check = str((10 - total % 10) % 10)
        variants.add(body + check)

    if len(raw) == 13 and raw.startswith("978"):
        body = raw[3:12]
        total = sum(int(digit) * weight for digit, weight in zip(body, range(10, 1, -1)))
        remainder = (11 - total % 11) % 11
        check = "X" if remainder == 10 else str(remainder)
        variants.add(body + check)

    return variants


def is_isbn_barcode(value: str) -> bool:
    digits = re.sub(r"\D", "", value or "")
    return len(digits) == 13 and digits.startswith(("978", "979"))
