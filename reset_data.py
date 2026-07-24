"""Phase 8 launch data reset.

Wipes all test/demo OPERATIONAL data (students, staff, technicians, wardens,
tasks, complaints, attendance, fees, receipts, documents, payment proofs,
photos, notifications, escalation logs, allotments, sessions and every login
except admin), and resets all beds to AVAILABLE.

KEEPS: the organization, its buildings/rooms/beds structure, org config
(building settings, document categories) and the admin account.

Run:            venv/Scripts/python reset_data.py
Full wipe too:  venv/Scripts/python reset_data.py --full
(--full additionally deletes buildings/rooms/beds + org config — for fresh
deployments; still keeps the org row and the admin account.)
"""
import os
import sys

from database import SessionLocal
from models import (Allotment, AllotmentAudit, AppUser, AttendanceRecord, Bed,
                    BuildingSettings, Document, DocumentCategory, EscalationLog,
                    FeeRecord, Notification, Organization, PaymentProof,
                    Property, Receipt, Room, Staff, StaffAttendance, Student,
                    TaskInstance, TaskPhoto, TaskSubitem, TaskTemplate,
                    Technician, Ticket, Warden, AuthSession)

UPLOAD_DIRS = ["uploads/documents", "uploads/payment_proofs",
               "uploads/receipts", "uploads/task_photos"]

OPERATIONAL_TABLES = [
    TaskPhoto, TaskSubitem, TaskInstance, TaskTemplate, StaffAttendance,
    AttendanceRecord, EscalationLog, Notification, Ticket,
    PaymentProof, Receipt, FeeRecord,
    Document, AllotmentAudit, Allotment,
    AuthSession,
    Student, Technician, Warden, Staff,
]


def clear_uploads():
    removed = 0
    for d in UPLOAD_DIRS:
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            path = os.path.join(d, name)
            if os.path.isfile(path):
                os.remove(path)
                removed += 1
    return removed


def main():
    full = "--full" in sys.argv
    db = SessionLocal()
    for model in OPERATIONAL_TABLES:
        n = db.query(model).delete()
        print(f"wiped {model.__tablename__}: {n}")
    # every login except the admin account
    n = db.query(AppUser).filter(AppUser.username != "admin").delete(
        synchronize_session=False)
    print(f"wiped app_users (except admin): {n}")
    # beds are structure, but their status/occupant is operational
    n = db.query(Bed).update({Bed.status: "AVAILABLE", Bed.student_id: None},
                             synchronize_session=False)
    print(f"beds reset to AVAILABLE: {n}")
    if full:
        for model in (BuildingSettings, DocumentCategory, Bed, Room, Property):
            n = db.query(model).delete(synchronize_session=False)
            print(f"wiped {model.__tablename__}: {n}")
    db.commit()
    files = clear_uploads()
    print(f"deleted uploaded files: {files}")
    orgs = db.query(Organization).all()
    admin = db.query(AppUser).filter(AppUser.username == "admin").first()
    print(f"KEPT organizations: {[o.name for o in orgs]} | admin account: {'yes' if admin else 'MISSING!'}")
    db.close()
    print("done")


if __name__ == "__main__":
    main()
