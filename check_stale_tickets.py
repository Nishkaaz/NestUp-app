from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from database import SessionLocal
from models import Ticket
from notifications import send_notification

STALE_THRESHOLD_HOURS = 24  # adjust as needed

def check_stale_tickets():
    db: Session = SessionLocal()
    cutoff = datetime.utcnow() - timedelta(hours=STALE_THRESHOLD_HOURS)

    stale_tickets = db.query(Ticket).filter(
        Ticket.status.in_(["ASSIGNED", "PENDING_ACCEPTANCE", "IN_PROGRESS", "REOPENED"]),
        Ticket.updated_at < cutoff
    ).all()

    print(f"Found {len(stale_tickets)} stale ticket(s).\n")

    for ticket in stale_tickets:
        send_notification(
            recipient="management",
            message=f"ESCALATION: Ticket #{ticket.id} (room {ticket.room_number}, {ticket.category}) "
                     f"has been unresolved for over {STALE_THRESHOLD_HOURS} hours. Status: {ticket.status}."
        )

    db.close()

if __name__ == "__main__":
    check_stale_tickets()