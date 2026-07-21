from database import SessionLocal
from models import Notification
from datetime import datetime

def send_notification(recipient: str, message: str):
    print(f"[NOTIFICATION] To: {recipient} | Message: {message}")

    db = SessionLocal()
    notif = Notification(recipient=recipient, message=message, created_at=datetime.utcnow())
    db.add(notif)
    db.commit()
    db.close()