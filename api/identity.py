import io
import json
import os
import subprocess

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from ledger.store import now_iso


MAX_UPLOAD = 4 * 1024 * 1024


def submit_application(store, account_id, checks, document=None, selfie=None):
    previous = store.conn.execute(
        "SELECT status FROM identities WHERE account_id = ?", (account_id,)
    ).fetchone()
    if previous and previous["status"] != "REJECTED":
        raise HTTPException(409, "You already have a pending or verified application.")
    store.conn.execute(
        "INSERT INTO identities VALUES (?, 'PENDING', ?, ?, ?, NULL, ?) "
        "ON CONFLICT(account_id) DO UPDATE SET status = 'PENDING', document = excluded.document, "
        "selfie = excluded.selfie, checks = excluded.checks, note = NULL, updated_at = excluded.updated_at",
        (account_id, document, selfie, json.dumps(checks), now_iso()),
    )
    store.append("IDENTITY_SUBMITTED", {"account_id": account_id})
    return {"status": "PENDING"}


def review_application(store, account_id, approved, note):
    status = "VERIFIED" if approved else "REJECTED"
    updated = store.conn.execute(
        "UPDATE identities SET status = ?, note = ?, document = NULL, selfie = NULL, updated_at = ? "
        "WHERE account_id = ? AND status = 'PENDING'",
        (status, note, now_iso(), account_id),
    )
    if not updated.rowcount:
        raise HTTPException(409, "There is no pending identity application for this account.")
    store.conn.execute("UPDATE accounts SET kyc_tier = ? WHERE account_id = ?", (int(approved), account_id))
    store.append("IDENTITY_REVIEWED", {"account_id": account_id, "status": status})
    return {"status": status}


def clean_photo(content):
    if len(content) > MAX_UPLOAD:
        raise ValueError("Each image must be 4 MB or smaller.")
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG"]) as image:
            if image.width * image.height > 16_000_000:
                raise ValueError("Each image must have 16 megapixels or fewer.")
            photo = ImageOps.exif_transpose(image).convert("RGB")
            photo.thumbnail((1600, 1600))
            output = io.BytesIO()
            photo.save(output, format="JPEG", quality=88)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Upload a valid JPG or PNG image.") from exc


def check_identity(document, selfie, owner_name):
    """Give the reviewer OCR and face-match signals when configured."""
    import unicodedata

    checks = {"document_name": "UNAVAILABLE", "face_match": "UNAVAILABLE"}
    tesseract = os.getenv("SECURELEDGER_TESSERACT")
    if tesseract:
        try:
            result = subprocess.run(
                [tesseract, "stdin", "stdout"],
                input=document, capture_output=True, timeout=8, check=True,
            )
            normalized_text = " ".join(unicodedata.normalize("NFKC", result.stdout.decode("utf-8", errors="replace")).casefold().split())
            normalized_name = " ".join(unicodedata.normalize("NFKC", owner_name).casefold().split())
            checks["document_name"] = "NAME_FOUND" if normalized_name in normalized_text else "REVIEW"
        except (OSError, subprocess.SubprocessError):
            pass

    detector_path = os.getenv("SECURELEDGER_FACE_DETECTOR")
    recognizer_path = os.getenv("SECURELEDGER_FACE_RECOGNIZER")
    if detector_path and recognizer_path:
        import cv2
        import numpy as np

        try:
            detector = cv2.FaceDetectorYN.create(detector_path, "", (320, 320))
            recognizer = cv2.FaceRecognizerSF.create(recognizer_path, "")
            features = []
            for photo in (document, selfie):
                image = cv2.imdecode(np.frombuffer(photo, dtype=np.uint8), cv2.IMREAD_COLOR)
                detector.setInputSize((image.shape[1], image.shape[0]))
                _, faces = detector.detect(image)
                if faces is None or len(faces) != 1:
                    checks["face_match"] = "REVIEW"
                    return checks
                features.append(recognizer.feature(recognizer.alignCrop(image, faces[0])))
            score = recognizer.match(*features, cv2.FaceRecognizerSF_FR_COSINE)
            checks["face_match"] = "POSSIBLE_MATCH" if score >= 0.45 else "REVIEW"
        except cv2.error:
            pass
    return checks
