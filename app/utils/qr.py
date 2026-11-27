import io
import segno


def generate_qr_png_bytes(url: str) -> bytes:
    """Generate a crisp, scannable PNG QR code strictly in memory (no disk temp files)."""
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=3)
    return buf.getvalue()
