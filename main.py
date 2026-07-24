from fastapi import FastAPI, Depends, File, Form, UploadFile, Request, Response, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from pydantic import BaseModel
from database import engine, SessionLocal
from models import (Base, Ticket, Technician, Notification, Student, AttendanceRecord,
                    Organization, Property, Warden, Staff, TaskTemplate, TaskInstance,
                    TaskSubitem, TaskPhoto, StaffAttendance, BuildingSettings, EscalationLog,
                    AppUser, AuthSession, Room, Bed, FeeRecord,
                    Allotment, AllotmentAudit, Document, DocumentCategory,
                    PaymentProof, Receipt)
from llm_extractor import extract_complaint_details, analyze_feedback
from notifications import send_notification
from datetime import datetime, date, timedelta
import hashlib
import os
import json
import secrets
import uuid

Base.metadata.create_all(bind=engine)

# lightweight column migrations for tables created before new columns existed
def ensure_column(table: str, column: str, ddl: str):
    with engine.connect() as conn:
        cols = [r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")]
        if column not in cols:
            conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            conn.commit()

ensure_column("task_photos", "flag", "flag VARCHAR DEFAULT 'ok'")
ensure_column("students", "active", "active VARCHAR DEFAULT 'active'")
ensure_column("technicians", "active", "active VARCHAR DEFAULT 'active'")
ensure_column("wardens", "active", "active VARCHAR DEFAULT 'active'")
ensure_column("app_users", "allotment_id", "allotment_id INTEGER")
ensure_column("fee_records", "allotment_id", "allotment_id INTEGER")
ensure_column("fee_records", "installment_no", "installment_no INTEGER")
ensure_column("fee_records", "escalation_level", "escalation_level VARCHAR DEFAULT ''")


def backfill_beds(db):
    """Idempotent: every room has `capacity` beds (A/B/C…), occupants linked.

    Safe to call repeatedly — only creates missing beds and assigns occupants
    who are not already linked to a bed.
    """
    for room in db.query(Room).all():
        beds = db.query(Bed).filter(Bed.room_id == room.id).all()
        existing_labels = {b.label for b in beds}
        for i in range(room.capacity):
            label = chr(ord("A") + i)
            if label not in existing_labels:
                bed = Bed(room_id=room.id, label=label, status="AVAILABLE")
                db.add(bed)
                beds.append(bed)
        db.flush()
        occupants = db.query(Student).filter(
            Student.property_id == room.property_id,
            Student.room_number == room.room_number
        ).order_by(Student.id).all()
        for student in occupants:
            already = db.query(Bed).filter(Bed.student_id == student.id).first()
            if already:
                continue
            free = next((b for b in sorted(beds, key=lambda b: b.label)
                         if b.status == "AVAILABLE" and not b.student_id), None)
            if free:
                free.status = "OCCUPIED"
                free.student_id = student.id
    db.commit()


def assign_student_bed(student, db):
    """If the student's room_number matches a Room in their property and the
    student has no bed yet, assign the first AVAILABLE bed. Skips gracefully."""
    if db.query(Bed).filter(Bed.student_id == student.id).first():
        return
    room = db.query(Room).filter(
        Room.property_id == student.property_id,
        Room.room_number == student.room_number
    ).first()
    if not room:
        return
    bed = db.query(Bed).filter(
        Bed.room_id == room.id, Bed.status == "AVAILABLE", Bed.student_id.is_(None)
    ).order_by(Bed.label).first()
    if bed:
        bed.status = "OCCUPIED"
        bed.student_id = student.id
        db.commit()


with SessionLocal() as _db:
    backfill_beds(_db)

UPLOAD_DIR = os.path.join("uploads", "task_photos")
os.makedirs(UPLOAD_DIR, exist_ok=True)

DOC_UPLOAD_DIR = os.path.join("uploads", "documents")
os.makedirs(DOC_UPLOAD_DIR, exist_ok=True)
DOC_MAX_BYTES = 10 * 1024 * 1024  # 10 MB

PROOF_UPLOAD_DIR = os.path.join("uploads", "payment_proofs")
os.makedirs(PROOF_UPLOAD_DIR, exist_ok=True)

RECEIPT_DIR = os.path.join("uploads", "receipts")
os.makedirs(RECEIPT_DIR, exist_ok=True)

DEFAULT_DOCUMENT_CATEGORIES = ["ID Proof", "Passport Photo", "College ID / Bonafide", "Guardian ID"]


def seed_document_categories(db):
    """Idempotent: every org gets the default document categories if it has none."""
    for org in db.query(Organization).all():
        if not db.query(DocumentCategory).filter(DocumentCategory.organization_id == org.id).first():
            for label in DEFAULT_DOCUMENT_CATEGORIES:
                db.add(DocumentCategory(organization_id=org.id, label=label))
    db.commit()


with SessionLocal() as _db:
    seed_document_categories(_db)

app = FastAPI()

app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ================= PYDANTIC MODELS =================
class OrganizationCreate(BaseModel):
    name: str

class PropertyCreate(BaseModel):
    organization_id: int
    name: str

class TicketCreate(BaseModel):
    property_id: int
    room_number: str
    category: str | None = None
    priority: str = "MEDIUM"
    description: str | None = None

class TechnicianCreate(BaseModel):
    organization_id: int
    name: str
    expertise: str
    phone: str | None = None

class StatusUpdate(BaseModel):
    status: str

class FeedbackInput(BaseModel):
    feedback: str

class VisitTimeProposal(BaseModel):
    visit_time: str

class StudentCreate(BaseModel):
    property_id: int
    name: str
    room_number: str

class WardenCreate(BaseModel):
    property_id: int
    name: str
    phone: str | None = None

class RollCallInput(BaseModel):
    date: str
    present_student_ids: list[int]

class LateArrivalUpdate(BaseModel):
    arrival_time: str

class RoomCreate(BaseModel):
    property_id: int
    room_number: str
    floor: str = "1"
    room_type: str = "non-AC"
    capacity: int

class RoomUpdate(BaseModel):
    room_number: str | None = None
    floor: str | None = None
    room_type: str | None = None
    capacity: int | None = None

class BedStatusUpdate(BaseModel):
    status: str

class BedAssign(BaseModel):
    student_id: int

class StudentUpdate(BaseModel):
    name: str | None = None
    room_number: str | None = None
    property_id: int | None = None
    active: str | None = None

class TechnicianUpdate(BaseModel):
    name: str | None = None
    expertise: str | None = None
    phone: str | None = None
    active: str | None = None

class WardenUpdate(BaseModel):
    name: str | None = None
    phone: str | None = None
    property_id: int | None = None
    active: str | None = None

class InstallmentIn(BaseModel):
    amount: int
    due_date: str  # "YYYY-MM-DD"

class AllotmentCreate(BaseModel):
    property_id: int
    room_id: int
    bed_id: int
    student_name: str
    student_phone: str | None = None
    negotiated_total: int
    booking_amount: int
    start_date: str
    end_date: str
    installments: list[InstallmentIn] = []
    ground_staff_id: int | None = None

PAYMENT_MODES = ("RTGS", "NEFT", "IMPS", "UPI", "Cheque", "Cash", "Deposit")

class AdmissionFormSubmit(BaseModel):
    admission_type: str  # New | Renewal
    student_name: str
    student_mobile: str
    student_email: str
    gender: str
    state: str
    city: str
    father_name: str
    father_mobile: str
    father_email: str
    mother_name: str
    mother_mobile: str
    mother_email: str
    college_name: str
    course_name: str
    year_semester: str
    remarks: str | None = None
    amount_in_words: str
    payment_mode: str
    payment_ref_no: str | None = None
    payment_date: str

class SendBackInput(BaseModel):
    note: str

class CancelInput(BaseModel):
    note: str | None = None

class DocumentCategoryCreate(BaseModel):
    label: str

class DocumentReview(BaseModel):
    status: str  # VERIFIED | REJECTED
    note: str | None = None

class FeeRecordUpdate(BaseModel):
    label: str | None = None
    amount: int | None = None
    due_date: str | None = None

class OfficePaymentInput(BaseModel):
    payment_mode: str
    payment_date: str | None = None  # ISO date, defaults to today

class ProofRejectInput(BaseModel):
    note: str | None = None


# ================= HELPERS =================
def assign_technician(category: str, property_id: int, db: Session, exclude_ids: list[int] = None):
    if not category:
        return None
    prop = db.query(Property).filter(Property.id == property_id).first()
    if not prop:
        return None
    exclude_ids = exclude_ids or []
    query = db.query(Technician).filter(
        Technician.organization_id == prop.organization_id,
        Technician.expertise.ilike(category)
    )
    if exclude_ids:
        query = query.filter(~Technician.id.in_(exclude_ids))
    technician = query.first()
    return technician.id if technician else None


# ================= ORGANIZATIONS / PROPERTIES =================
@app.post("/organizations")
def create_organization(org: OrganizationCreate, db: Session = Depends(get_db)):
    db_org = Organization(**org.dict())
    db.add(db_org)
    db.commit()
    db.refresh(db_org)
    return db_org

@app.get("/organizations")
def list_organizations(db: Session = Depends(get_db)):
    return db.query(Organization).all()

@app.post("/properties")
def create_property(prop: PropertyCreate, request: Request, db: Session = Depends(get_db)):
    # Phase 8: buildings are admin-only. require_modules is defined later in this
    # file, so the check runs inline (function bodies resolve names at call time).
    user = get_session_user(request, db)
    if not user or "admin" not in user_roles(user, db):
        raise HTTPException(status_code=403, detail="Only admin can add buildings")
    db_prop = Property(**prop.dict())
    db.add(db_prop)
    db.commit()
    db.refresh(db_prop)
    return db_prop

@app.get("/organizations/{org_id}/properties")
def list_properties(org_id: int, db: Session = Depends(get_db)):
    return db.query(Property).filter(Property.organization_id == org_id).all()


# ================= TICKETS =================
@app.post("/tickets")
def create_ticket(ticket: TicketCreate, db: Session = Depends(get_db)):
    ticket_data = ticket.dict()

    if not ticket_data.get("category") and ticket_data.get("description"):
        extracted = extract_complaint_details(ticket_data["description"])
        ticket_data["category"] = extracted.get("category")
        ticket_data["priority"] = extracted.get("priority", "MEDIUM")

    db_ticket = Ticket(**ticket_data)
    technician_id = assign_technician(db_ticket.category, db_ticket.property_id, db)
    db_ticket.technician_id = technician_id

    db_ticket.status = "UNASSIGNED_ESCALATE" if technician_id is None else "PENDING_ACCEPTANCE"

    db.add(db_ticket)
    db.commit()
    db.refresh(db_ticket)

    if technician_id:
        technician = db.query(Technician).filter(Technician.id == technician_id).first()
        send_notification(
            recipient=technician.phone,
            message=f"New ticket #{db_ticket.id}: {db_ticket.category} issue in room {db_ticket.room_number} - {db_ticket.description}"
        )
    else:
        send_notification(
            recipient="management",
            message=f"ESCALATION: Ticket #{db_ticket.id} has no matching technician for category '{db_ticket.category}' - room {db_ticket.room_number}"
        )

    return db_ticket


@app.get("/tickets")
def list_tickets(property_id: int, db: Session = Depends(get_db)):
    return db.query(Ticket).filter(Ticket.property_id == property_id).all()


@app.get("/organizations/{org_id}/tickets")
def get_org_tickets(org_id: int, db: Session = Depends(get_db)):
    properties = db.query(Property).filter(Property.organization_id == org_id).all()
    property_ids = [p.id for p in properties]
    property_lookup = {p.id: p.name for p in properties}

    tickets = db.query(Ticket).filter(Ticket.property_id.in_(property_ids)).all()

    result = []
    for t in tickets:
        row = {c.name: getattr(t, c.name) for c in t.__table__.columns}
        row["property_name"] = property_lookup.get(t.property_id)
        result.append(row)
    return result


@app.get("/tickets/{ticket_id}")
def get_ticket(ticket_id: int, db: Session = Depends(get_db)):
    return db.query(Ticket).filter(Ticket.id == ticket_id).first()


@app.get("/tickets/escalated/all")
def get_escalated_tickets(property_id: int, db: Session = Depends(get_db)):
    return db.query(Ticket).filter(Ticket.property_id == property_id, Ticket.status == "UNASSIGNED_ESCALATE").all()


@app.patch("/tickets/{ticket_id}/status")
def update_ticket_status(ticket_id: int, update: StatusUpdate, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}
    ticket.status = update.status
    db.commit()
    db.refresh(ticket)
    if update.status == "RESOLVED":
        send_notification(
            recipient=ticket.room_number,
            message=f"Your complaint (ticket #{ticket.id}) has been marked resolved. Please confirm if the issue is fixed."
        )
    return ticket


@app.post("/tickets/{ticket_id}/accept")
def accept_ticket(ticket_id: int, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}
    ticket.status = "ASSIGNED"
    db.commit()
    db.refresh(ticket)
    return ticket


@app.post("/tickets/{ticket_id}/reject")
def reject_ticket(ticket_id: int, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}

    rejected_ids = [int(x) for x in ticket.rejected_technician_ids.split(",") if x]
    if ticket.technician_id:
        rejected_ids.append(ticket.technician_id)
    ticket.rejected_technician_ids = ",".join(str(i) for i in rejected_ids)

    new_technician_id = assign_technician(ticket.category, ticket.property_id, db, exclude_ids=rejected_ids)
    ticket.technician_id = new_technician_id

    if new_technician_id is None:
        ticket.status = "UNASSIGNED_ESCALATE"
        db.commit()
        db.refresh(ticket)
        send_notification(
            recipient="management",
            message=f"Ticket #{ticket.id} rejected by all available technicians in '{ticket.category}'. Needs manual assignment."
        )
    else:
        ticket.status = "PENDING_ACCEPTANCE"
        db.commit()
        db.refresh(ticket)
        new_tech = db.query(Technician).filter(Technician.id == new_technician_id).first()
        send_notification(
            recipient=new_tech.phone,
            message=f"New ticket #{ticket.id}: {ticket.category} issue in room {ticket.room_number} - {ticket.description}"
        )
    return ticket


@app.post("/tickets/{ticket_id}/propose-time")
def propose_visit_time(ticket_id: int, proposal: VisitTimeProposal, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}
    ticket.proposed_visit_time = proposal.visit_time
    ticket.visit_time_status = "PROPOSED"
    db.commit()
    db.refresh(ticket)
    send_notification(
        recipient=ticket.room_number,
        message=f"Technician proposed visiting at {proposal.visit_time} for ticket #{ticket.id}. Please confirm."
    )
    return ticket


@app.post("/tickets/{ticket_id}/respond-time")
def respond_visit_time(ticket_id: int, accept: bool, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}

    if accept:
        ticket.visit_time_status = "ACCEPTED"
        db.commit()
        db.refresh(ticket)
        technician = db.query(Technician).filter(Technician.id == ticket.technician_id).first()
        send_notification(
            recipient=technician.phone if technician else "management",
            message=f"Student accepted visit time {ticket.proposed_visit_time} for ticket #{ticket.id}."
        )
    else:
        ticket.visit_time_reject_count = (ticket.visit_time_reject_count or 0) + 1
        ticket.visit_time_status = "REJECTED"
        ticket.proposed_visit_time = None

        if ticket.visit_time_reject_count >= 2:
            rejected_ids = [int(x) for x in ticket.rejected_technician_ids.split(",") if x]
            if ticket.technician_id:
                rejected_ids.append(ticket.technician_id)
            ticket.rejected_technician_ids = ",".join(str(i) for i in rejected_ids)

            new_technician_id = assign_technician(ticket.category, ticket.property_id, db, exclude_ids=rejected_ids)
            ticket.technician_id = new_technician_id
            ticket.visit_time_reject_count = 0
            ticket.visit_time_status = None

            if new_technician_id is None:
                ticket.status = "UNASSIGNED_ESCALATE"
                db.commit()
                db.refresh(ticket)
                send_notification(
                    recipient="management",
                    message=f"Ticket #{ticket.id}: student rejected 2 proposed times, no other technician available in '{ticket.category}'."
                )
            else:
                ticket.status = "PENDING_ACCEPTANCE"
                db.commit()
                db.refresh(ticket)
                new_tech = db.query(Technician).filter(Technician.id == new_technician_id).first()
                send_notification(
                    recipient=new_tech.phone,
                    message=f"Reassigned ticket #{ticket.id}: previous technician's proposed times were rejected twice."
                )
        else:
            db.commit()
            db.refresh(ticket)
            technician = db.query(Technician).filter(Technician.id == ticket.technician_id).first()
            send_notification(
                recipient=technician.phone if technician else "management",
                message=f"Student rejected the proposed time for ticket #{ticket.id} (rejection {ticket.visit_time_reject_count}/2)."
            )
    return ticket


@app.post("/tickets/{ticket_id}/feedback")
def submit_feedback(ticket_id: int, feedback: FeedbackInput, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        return {"message": "Ticket not found"}

    result = analyze_feedback(feedback.feedback)

    if result["resolved"]:
        ticket.status = "CLOSED"
        db.commit()
        db.refresh(ticket)
        send_notification(
            recipient="management",
            message=f"Ticket #{ticket.id} confirmed resolved by student. Reason: {result['reason']}"
        )
    else:
        ticket.status = "REOPENED"
        db.commit()
        db.refresh(ticket)
        technician = db.query(Technician).filter(Technician.id == ticket.technician_id).first()
        recipient = technician.phone if technician else "management"
        send_notification(
            recipient=recipient,
            message=f"Ticket #{ticket.id} REOPENED - student says not resolved. Reason: {result['reason']}"
        )
    return ticket


# ================= TECHNICIANS =================
@app.post("/technicians")
def create_technician(tech: TechnicianCreate, db: Session = Depends(get_db)):
    db_tech = Technician(**tech.dict())
    db.add(db_tech)
    db.commit()
    db.refresh(db_tech)
    credentials = create_login(db, name=db_tech.name, role="technician",
                               link_field="technician_id", link_id=db_tech.id,
                               organization_id=db_tech.organization_id)
    return {**person_payload(db_tech, "technician_id", db), "credentials": credentials}

@app.get("/technicians")
def list_technicians(organization_id: int, db: Session = Depends(get_db)):
    techs = db.query(Technician).filter(Technician.organization_id == organization_id).all()
    return [person_payload(t, "technician_id", db) for t in techs]

@app.patch("/technicians/{tech_id}")
def update_technician(tech_id: int, update: TechnicianUpdate, db: Session = Depends(get_db)):
    tech = db.query(Technician).filter(Technician.id == tech_id).first()
    if not tech:
        return {"message": "Technician not found"}
    for key, value in {k: v for k, v in update.dict().items() if v is not None}.items():
        setattr(tech, key, value)
    db.commit()
    db.refresh(tech)
    if update.active is not None:
        sync_login_active(db, "technician_id", tech.id, update.active)
    return person_payload(tech, "technician_id", db)

@app.delete("/technicians/{tech_id}")
def delete_technician(tech_id: int, db: Session = Depends(get_db)):
    tech = db.query(Technician).filter(Technician.id == tech_id).first()
    if tech:
        db.delete(tech)
        db.commit()
        return {"message": f"Technician {tech_id} deleted"}
    return {"message": "Technician not found"}


# ================= STUDENTS =================
@app.post("/students")
def create_student(student: StudentCreate, db: Session = Depends(get_db)):
    db_student = Student(**student.dict())
    db.add(db_student)
    db.commit()
    db.refresh(db_student)
    assign_student_bed(db_student, db)
    prop = db.query(Property).filter(Property.id == db_student.property_id).first()
    credentials = create_login(db, name=db_student.name, role="student",
                               link_field="student_id", link_id=db_student.id,
                               property_id=db_student.property_id,
                               organization_id=prop.organization_id if prop else None)
    return {**person_payload(db_student, "student_id", db), "credentials": credentials}

@app.get("/students")
def list_students(property_id: int, db: Session = Depends(get_db)):
    students = db.query(Student).filter(Student.property_id == property_id).all()
    return [person_payload(s, "student_id", db) for s in students]

@app.patch("/students/{student_id}")
def update_student(student_id: int, update: StudentUpdate, db: Session = Depends(get_db)):
    student = db.query(Student).filter(Student.id == student_id).first()
    if not student:
        return {"message": "Student not found"}
    for key, value in {k: v for k, v in update.dict().items() if v is not None}.items():
        setattr(student, key, value)
    db.commit()
    db.refresh(student)
    if update.active is not None:
        sync_login_active(db, "student_id", student.id, update.active)
    if update.room_number is not None or update.property_id is not None:
        assign_student_bed(student, db)
    return person_payload(student, "student_id", db)

@app.get("/students/{student_id}/tickets")
def get_student_tickets(student_id: int, db: Session = Depends(get_db)):
    student = db.query(Student).filter(Student.id == student_id).first()
    if not student:
        return []
    return db.query(Ticket).filter(
        Ticket.property_id == student.property_id,
        Ticket.room_number == student.room_number
    ).all()


# ================= WARDENS =================
@app.post("/wardens")
def create_warden(warden: WardenCreate, db: Session = Depends(get_db)):
    db_warden = Warden(**warden.dict())
    db.add(db_warden)
    db.commit()
    db.refresh(db_warden)
    prop = db.query(Property).filter(Property.id == db_warden.property_id).first()
    credentials = create_login(db, name=db_warden.name, role="warden",
                               link_field="warden_id", link_id=db_warden.id,
                               property_id=db_warden.property_id,
                               organization_id=prop.organization_id if prop else None)
    return {**person_payload(db_warden, "warden_id", db), "credentials": credentials}

@app.get("/wardens")
def list_wardens(property_id: int, db: Session = Depends(get_db)):
    wardens = db.query(Warden).filter(Warden.property_id == property_id).all()
    return [person_payload(w, "warden_id", db) for w in wardens]

@app.patch("/wardens/{warden_id}")
def update_warden(warden_id: int, update: WardenUpdate, db: Session = Depends(get_db)):
    warden = db.query(Warden).filter(Warden.id == warden_id).first()
    if not warden:
        return {"message": "Warden not found"}
    for key, value in {k: v for k, v in update.dict().items() if v is not None}.items():
        setattr(warden, key, value)
    db.commit()
    db.refresh(warden)
    if update.active is not None:
        sync_login_active(db, "warden_id", warden.id, update.active)
    return person_payload(warden, "warden_id", db)

@app.delete("/wardens/{warden_id}")
def delete_warden(warden_id: int, db: Session = Depends(get_db)):
    warden = db.query(Warden).filter(Warden.id == warden_id).first()
    if warden:
        db.delete(warden)
        db.commit()
        return {"message": f"Warden {warden_id} deleted"}
    return {"message": "Warden not found"}


# ================= ATTENDANCE =================
@app.post("/attendance/rollcall")
def submit_rollcall(data: RollCallInput, property_id: int, db: Session = Depends(get_db)):
    students = db.query(Student).filter(Student.property_id == property_id).all()
    if not students:
        return {"message": "No students found for this property"}
    student_ids = [s.id for s in students]
    existing = {r.student_id: r for r in db.query(AttendanceRecord).filter(
        AttendanceRecord.student_id.in_(student_ids),
        AttendanceRecord.date == data.date
    ).all()}
    for student in students:
        status = "PRESENT" if student.id in data.present_student_ids else "ABSENT"
        record = existing.get(student.id)
        if record:
            # Re-submitting a roll call updates records but never erases a LATE arrival
            if record.status != "LATE":
                record.status = status
        else:
            db.add(AttendanceRecord(student_id=student.id, date=data.date, status=status))
    db.commit()
    return {"message": f"Roll call recorded for {data.date}", "updated_existing": len(existing) > 0}

@app.patch("/attendance/{record_id}/late-arrival")
def mark_late_arrival(record_id: int, update: LateArrivalUpdate, db: Session = Depends(get_db)):
    record = db.query(AttendanceRecord).filter(AttendanceRecord.id == record_id).first()
    if not record:
        return {"message": "Record not found"}
    if record.status != "ABSENT":
        return {"message": f"Record is already {record.status} - only ABSENT records can be marked late"}
    record.status = "LATE"
    record.arrival_time = update.arrival_time
    db.commit()
    db.refresh(record)
    student = db.query(Student).filter(Student.id == record.student_id).first()
    if student:
        send_notification(
            recipient="management",
            message=f"Late arrival: {student.name} (room {student.room_number}) returned at {update.arrival_time} on {record.date}"
        )
    return record

@app.get("/attendance/student/{student_id}")
def get_student_attendance(student_id: int, db: Session = Depends(get_db)):
    return db.query(AttendanceRecord).filter(AttendanceRecord.student_id == student_id).order_by(AttendanceRecord.date.desc()).all()

@app.get("/attendance/student/{student_id}/summary")
def get_student_attendance_summary(student_id: int, db: Session = Depends(get_db)):
    records = db.query(AttendanceRecord).filter(AttendanceRecord.student_id == student_id).all()
    total = len(records)
    present = sum(1 for r in records if r.status == "PRESENT")
    absent = sum(1 for r in records if r.status == "ABSENT")
    late = sum(1 for r in records if r.status == "LATE")
    percentage = round((present + late) / total * 100, 1) if total else 0
    return {"total": total, "present": present, "absent": absent, "late": late, "attendance_percentage": percentage}

@app.get("/attendance/property/{property_id}/{date}")
def get_attendance_for_date(property_id: int, date: str, db: Session = Depends(get_db)):
    student_ids = [s.id for s in db.query(Student).filter(Student.property_id == property_id).all()]
    return db.query(AttendanceRecord).filter(AttendanceRecord.student_id.in_(student_ids), AttendanceRecord.date == date).all()


# ================= NOTIFICATIONS =================
@app.get("/notifications/{recipient}")
def get_notifications(recipient: str, db: Session = Depends(get_db)):
    return db.query(Notification).filter(Notification.recipient == recipient).order_by(Notification.created_at.desc()).all()

@app.patch("/notifications/{notification_id}/read")
def mark_read(notification_id: int, db: Session = Depends(get_db)):
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if notif:
        notif.is_read = "read"
        db.commit()
        db.refresh(notif)
    return notif


# ================= STAFF DUTY MODULE =================
class StaffCreate(BaseModel):
    organization_id: int
    property_id: int
    name: str
    phone: str | None = None
    duties: str = ""  # comma-separated

class TaskTemplateCreate(BaseModel):
    organization_id: int
    property_id: int
    title: str
    icon: str = "🧹"
    staff_ids: str  # comma-separated staff ids
    task_type: str = "simple"  # simple | checklist | substeps
    subitem_labels: list[str] = []
    schedule_time: str  # "08:00"
    deadline_time: str  # "08:30"
    recurrence_type: str = "daily"  # daily | weekly | custom
    recurrence_days: str = ""  # weekly: "0,1,2,3,4,5" (Mon=0); custom: "2026-07-20,..."
    photo_required: str = "yes"
    photo_count: int = 1
    reminder_minutes: int = 15
    escalate_mgmt_minutes: int = 30
    escalate_admin_minutes: int = 120
    urgent: str = "no"

class CantDoInput(BaseModel):
    reason: str


# ---- Recurring task engine ----
def template_runs_on(template, target: date) -> bool:
    if template.recurrence_type == "daily":
        return True
    if template.recurrence_type == "weekly":
        days = [int(x) for x in template.recurrence_days.split(",") if x.strip()]
        return target.weekday() in days
    if template.recurrence_type == "custom":
        dates = [x.strip() for x in template.recurrence_days.split(",") if x.strip()]
        return target.isoformat() in dates
    return False


def generate_instances_for_date(target: date, db: Session) -> int:
    """Create task instances from active templates for a date. Idempotent."""
    created = 0
    templates = db.query(TaskTemplate).filter(TaskTemplate.active == "active").all()
    for t in templates:
        if not template_runs_on(t, target):
            continue
        staff_ids = [int(x) for x in t.staff_ids.split(",") if x.strip()]
        for sid in staff_ids:
            exists = db.query(TaskInstance).filter(
                TaskInstance.template_id == t.id,
                TaskInstance.staff_id == sid,
                TaskInstance.date == target.isoformat()
            ).first()
            if exists:
                continue
            instance = TaskInstance(
                template_id=t.id, staff_id=sid, property_id=t.property_id,
                date=target.isoformat(), title=t.title, icon=t.icon,
                task_type=t.task_type, schedule_time=t.schedule_time,
                deadline_time=t.deadline_time
            )
            db.add(instance)
            db.flush()
            try:
                labels = json.loads(t.subitem_labels or "[]")
            except json.JSONDecodeError:
                labels = []
            for label in labels:
                db.add(TaskSubitem(instance_id=instance.id, label=label))
            created += 1
    db.commit()
    return created


def generate_instances_job():
    db = SessionLocal()
    try:
        generate_instances_for_date(date.today(), db)
    finally:
        db.close()


# ---- Escalation engine (Staff -> Management -> Admin; warden tier optional per building) ----
def get_building_settings(db: Session, property_id: int) -> BuildingSettings:
    settings = db.query(BuildingSettings).filter(BuildingSettings.property_id == property_id).first()
    if not settings:
        settings = BuildingSettings(property_id=property_id)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def log_escalation(db: Session, instance, level: str, recipient: str, message: str):
    db.add(EscalationLog(instance_id=instance.id, level=level, recipient=recipient, message=message))
    db.commit()
    send_notification(recipient=recipient, message=message)


def check_escalations(db: Session) -> int:
    """Fire due escalation steps for overdue task instances. Idempotent via escalation_log."""
    now = datetime.now()
    open_instances = db.query(TaskInstance).filter(
        TaskInstance.status.in_(["PENDING", "IN_PROGRESS"]),
        TaskInstance.date <= now.date().isoformat()
    ).all()
    fired = 0
    for inst in open_instances:
        deadline = datetime.fromisoformat(f"{inst.date}T{inst.deadline_time}:00")
        elapsed_min = (now - deadline).total_seconds() / 60
        if elapsed_min < 0:
            continue
        sent = {row.level for row in db.query(EscalationLog).filter(EscalationLog.instance_id == inst.id).all()}
        template = db.query(TaskTemplate).filter(TaskTemplate.id == inst.template_id).first()
        settings = get_building_settings(db, inst.property_id)
        staff = db.query(Staff).filter(Staff.id == inst.staff_id).first()
        staff_name = staff.name if staff else f"staff #{inst.staff_id}"
        prop = db.query(Property).filter(Property.id == inst.property_id).first()
        building = prop.name if prop else f"building #{inst.property_id}"
        overdue_txt = f"{int(elapsed_min)} min overdue"
        base = f"{inst.title} - {building} - assigned to {staff_name} - {overdue_txt}"

        reminder_min = settings.reminder_minutes if settings.reminder_minutes is not None else (template.reminder_minutes if template else 15)
        mgmt_min = settings.escalate_mgmt_minutes if settings.escalate_mgmt_minutes is not None else (template.escalate_mgmt_minutes if template else 30)
        admin_min = settings.escalate_admin_minutes if settings.escalate_admin_minutes is not None else (template.escalate_admin_minutes if template else 120)

        if template and template.urgent == "yes":
            # urgent: management + admin in parallel, skipping the queue
            if "management" not in sent:
                log_escalation(db, inst, "management", "management", f"URGENT TASK OVERDUE: {base}")
                fired += 1
            if "admin" not in sent:
                log_escalation(db, inst, "admin", "admin", f"URGENT TASK OVERDUE: {base}")
                fired += 1
            continue

        if "staff_reminder" not in sent and elapsed_min >= reminder_min:
            log_escalation(db, inst, "staff_reminder", f"staff:{inst.staff_id}", f"Reminder: {base}")
            fired += 1
        if settings.warden_enabled == "yes" and "warden" not in sent and elapsed_min >= mgmt_min:
            log_escalation(db, inst, "warden", "warden", f"Staff task overdue in your building: {base}")
            fired += 1
        if "management" not in sent and elapsed_min >= mgmt_min:
            log_escalation(db, inst, "management", "management", f"Task overdue: {base}")
            fired += 1
        if "admin" not in sent and elapsed_min >= admin_min:
            log_escalation(db, inst, "admin", "admin", f"Unresolved task: {base}")
            fired += 1
    return fired


def escalation_job():
    db = SessionLocal()
    try:
        check_escalations(db)
    finally:
        db.close()


scheduler = None

@app.on_event("startup")
def start_task_engine():
    global scheduler
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger
    generate_instances_job()  # generate today's instances on server start if missing
    scheduler = BackgroundScheduler()
    scheduler.add_job(generate_instances_job, CronTrigger(hour=0, minute=5))
    scheduler.add_job(escalation_job, IntervalTrigger(seconds=30))
    scheduler.add_job(fee_escalation_job, CronTrigger(hour=9, minute=17))
    scheduler.start()


# ================= PHASE 3: UNIFIED LOGIN & SESSIONS =================
# (helpers defined before the endpoints below — FastAPI evaluates Depends()
# defaults at function definition time, so these must precede their callers)
SESSION_COOKIE = "session_token"
SESSION_TTL_HOURS = 12


def hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.encode()).hexdigest()


def generate_username(db, name: str) -> str:
    """lowercase first token of the name; append a number if taken (rekha, rekha2…)."""
    base = "".join(ch for ch in (name.strip().split() or ["user"])[0].lower() if ch.isalnum()) or "user"
    username = base
    n = 2
    while db.query(AppUser).filter(AppUser.username == username).first():
        username = f"{base}{n}"
        n += 1
    return username


def generate_pin() -> str:
    return str(secrets.randbelow(9000) + 1000)


def create_login(db, *, name: str, role: str, link_field: str, link_id: int,
                 property_id: int | None = None, organization_id: int | None = None) -> dict:
    """Create an AppUser login for a person; returns the one-time plaintext credentials."""
    username = generate_username(db, name)
    pin = generate_pin()
    user = AppUser(username=username, pin_hash=hash_pin(pin), name=name, roles=role,
                   property_id=property_id, organization_id=organization_id,
                   **{link_field: link_id})
    db.add(user)
    db.commit()
    return {"username": username, "pin": pin}


def person_payload(person, link_field: str, db) -> dict:
    """Person row as a dict + active + username from the linked AppUser (null if none)."""
    data = {c.name: getattr(person, c.name) for c in person.__table__.columns}
    user = db.query(AppUser).filter(getattr(AppUser, link_field) == person.id).first()
    data["username"] = user.username if user else None
    return data


def sync_login_active(db, link_field: str, person_id: int, active: str):
    """Mirror a person's active flag onto their linked AppUser."""
    user = db.query(AppUser).filter(getattr(AppUser, link_field) == person_id).first()
    if user:
        user.active = active
        db.commit()


def get_session_user(request: Request, db: Session) -> AppUser | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    sess = db.query(AuthSession).filter(AuthSession.token == token).first()
    if not sess or sess.expires_at < datetime.utcnow():
        return None
    return db.query(AppUser).filter(AppUser.id == sess.user_id, AppUser.active == "active").first()


def require_user(request: Request, db: Session = Depends(get_db)) -> AppUser:
    user = get_session_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not logged in")
    return user


def user_roles(user: AppUser, db: Session) -> set:
    """Roles from the user record, expanded by the linked staff record's duties."""
    roles = {r.strip() for r in (user.roles or "").split(",") if r.strip()}
    if user.staff_id:
        staff = db.query(Staff).filter(Staff.id == user.staff_id).first()
        if staff:
            roles.add("staff")
            for d in (staff.duties or "").split(","):
                d = d.strip()
                if d in ("warden", "management", "technician"):
                    roles.add(d)
    return roles


def compute_modules(user: AppUser, db: Session) -> list:
    roles = user_roles(user, db)
    if "admin" in roles:
        # Phase 7: the admin is not a resident — oversight views + management tabs only,
        # never personal tiles (My Complaints / My Attendance / Ticket Inbox / Today's Work)
        return ["ov-attendance", "ov-maintenance", "ov-fees", "ov-housekeeping",
                "ov-vacancy", "admin"]
    modules = []
    if "student" in roles and not user.allotment_id:
        # legacy student (no allotment): complaints + attendance, unchanged
        modules += ["my-complaints", "my-attendance"]
    if "technician" in roles:
        modules += ["ticket-inbox"]
    if "staff" in roles and "management" not in roles:
        # Phase 8: staff home is Today's Work + punch-in ONLY; management-duty
        # staff get the management home instead (no floor-task tile)
        modules += ["my-tasks"]
    if "warden" in roles:
        modules += ["roll-call", "late-arrivals", "records"]
    if "management" in roles:
        # Phase 8 role-final home: Problems, Task Responsibilities, Rooms & Beds,
        # Notifications. "exceptions" stays for endpoint access but has no home tile.
        modules += ["exceptions", "mg-problems", "mg-templates", "mg-rooms", "mg-notifications"]
    if "intern" in roles:
        # interns may create allotments and nothing else
        modules += ["allotment-create"]
    if user.allotment_id:
        # allotment-linked login: the tile set is driven by the allotment status
        allotment = db.query(Allotment).filter(Allotment.id == user.allotment_id).first()
        if allotment and allotment.status == "APPROVED":
            # approved admission unlocks the full resident set:
            # maintenance, fees, receipts, attendance, documents
            modules += ["my-complaints", "my-fees", "my-receipts",
                        "my-attendance", "my-documents"]
        else:
            # pre-approval (reserved / submitted / sent back): form + documents only
            modules += ["admission", "my-documents"]
    return modules


def require_modules(*module_keys):
    def dep(request: Request, db: Session = Depends(get_db)) -> AppUser:
        user = get_session_user(request, db)
        if not user:
            raise HTTPException(status_code=401, detail="Not logged in")
        allowed = compute_modules(user, db)
        if not any(k in allowed for k in module_keys):
            raise HTTPException(status_code=403, detail="You don't have access to this module")
        return user
    return dep


def can_act_for_staff(user: AppUser, staff_id: int, db: Session) -> bool:
    roles = user_roles(user, db)
    return user.staff_id == staff_id or "management" in roles or "admin" in roles


# ================= ROOMS & BEDS (PHASE 6A-pre) =================
def room_payload(room: Room, db: Session) -> dict:
    beds = db.query(Bed).filter(Bed.room_id == room.id).order_by(Bed.label).all()
    names = {s.id: s.name for s in db.query(Student).filter(
        Student.id.in_([b.student_id for b in beds if b.student_id])).all()} if any(b.student_id for b in beds) else {}
    bed_rows = []
    for b in beds:
        row = {"id": b.id, "label": b.label, "status": b.status,
               "student_id": b.student_id, "occupant": names.get(b.student_id)}
        if b.student_id:
            fees = db.query(FeeRecord).filter(FeeRecord.student_id == b.student_id,
                                              FeeRecord.status != "VOID").all()
            row["fees"] = {
                "paid": sum(f.amount for f in fees if f.status == "PAID"),
                "remaining": sum(f.amount for f in fees if f.status == "PENDING"),
            }
        else:
            row["fees"] = None
        bed_rows.append(row)
    return {
        "id": room.id, "property_id": room.property_id, "room_number": room.room_number,
        "floor": room.floor, "room_type": room.room_type, "capacity": room.capacity,
        "occupied": sum(1 for b in beds if b.status == "OCCUPIED"),
        "beds": bed_rows,
    }


@app.get("/rooms")
def list_rooms(property_id: int, db: Session = Depends(get_db),
               user: AppUser = Depends(require_modules("admin", "allotment-create", "exceptions"))):
    rooms = db.query(Room).filter(Room.property_id == property_id).order_by(Room.room_number).all()
    return [room_payload(r, db) for r in rooms]


@app.post("/rooms")
def create_room(room: RoomCreate, db: Session = Depends(get_db),
                user: AppUser = Depends(require_modules("admin", "exceptions"))):
    # Phase 8: management may add/edit rooms & beds in the org's buildings
    room_prop = db.query(Property).filter(Property.id == room.property_id).first()
    if not room_prop or room_prop.organization_id != user.organization_id:
        raise HTTPException(status_code=400, detail="Building not found in your organization")
    dup = db.query(Room).filter(Room.property_id == room.property_id,
                                Room.room_number == room.room_number).first()
    if dup:
        raise HTTPException(status_code=400, detail=f"Room {room.room_number} already exists in this building")
    db_room = Room(**room.dict())
    db.add(db_room)
    db.commit()
    db.refresh(db_room)
    for i in range(db_room.capacity):
        db.add(Bed(room_id=db_room.id, label=chr(ord("A") + i), status="AVAILABLE"))
    db.commit()
    backfill_beds(db)  # auto-assign any existing students matching this room
    return room_payload(db_room, db)


@app.patch("/rooms/{room_id}")
def update_room(room_id: int, update: RoomUpdate, db: Session = Depends(get_db),
                user: AppUser = Depends(require_modules("admin", "exceptions"))):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=404, detail="Room not found")
    renamed = update.room_number is not None and update.room_number != room.room_number
    if renamed:
        dup = db.query(Room).filter(Room.property_id == room.property_id,
                                    Room.room_number == update.room_number).first()
        if dup:
            raise HTTPException(status_code=400, detail=f"Room {update.room_number} already exists in this building")
    for key in ("room_number", "floor", "room_type"):
        value = getattr(update, key)
        if value is not None:
            setattr(room, key, value)
    if update.capacity is not None and update.capacity != room.capacity:
        beds = db.query(Bed).filter(Bed.room_id == room.id).order_by(Bed.label).all()
        occupied = sum(1 for b in beds if b.status == "OCCUPIED")
        if update.capacity > len(beds):
            # append beds with the next letters after the highest existing label
            next_ord = max((ord(b.label) for b in beds), default=ord("A") - 1) + 1
            for i in range(update.capacity - len(beds)):
                db.add(Bed(room_id=room.id, label=chr(next_ord + i), status="AVAILABLE"))
        elif update.capacity < len(beds):
            if update.capacity < occupied:
                raise HTTPException(status_code=400, detail="New capacity is below the occupied bed count")
            removable = [b for b in sorted(beds, key=lambda b: b.label, reverse=True)
                         if b.status != "OCCUPIED"]
            to_remove = len(beds) - update.capacity
            if len(removable) < to_remove:
                raise HTTPException(status_code=400, detail="Not enough removable (non-occupied) beds")
            for b in removable[:to_remove]:
                db.delete(b)
        room.capacity = update.capacity
    db.commit()
    db.refresh(room)
    if renamed:
        backfill_beds(db)  # pick up students matching the new room_number
    return room_payload(room, db)


@app.delete("/rooms/{room_id}")
def delete_room(room_id: int, db: Session = Depends(get_db),
                user: AppUser = Depends(require_modules("admin"))):
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=404, detail="Room not found")
    beds = db.query(Bed).filter(Bed.room_id == room.id).all()
    if any(b.status == "OCCUPIED" for b in beds):
        raise HTTPException(status_code=400, detail="Room has occupants — vacate all beds first")
    for b in beds:
        db.delete(b)
    db.delete(room)
    db.commit()
    return {"message": f"Room {room_id} deleted"}


@app.patch("/beds/{bed_id}")
def update_bed_status(bed_id: int, update: BedStatusUpdate, db: Session = Depends(get_db),
                      user: AppUser = Depends(require_modules("admin", "exceptions"))):
    bed = db.query(Bed).filter(Bed.id == bed_id).first()
    if not bed:
        raise HTTPException(status_code=404, detail="Bed not found")
    status = update.status.upper()
    if status == "OCCUPIED":
        raise HTTPException(status_code=400, detail="Assign a student to occupy a bed")
    if status not in ("AVAILABLE", "BLOCKED", "CLEANING"):
        raise HTTPException(status_code=400, detail="Status must be AVAILABLE, BLOCKED or CLEANING")
    if bed.status in ("RESERVED", "BOOKED"):
        raise HTTPException(status_code=400, detail="Bed is held by an allotment — cancel the allotment instead")
    # manual housekeeping transitions: AVAILABLE<->BLOCKED, OCCUPIED->CLEANING, CLEANING->AVAILABLE
    allowed = {
        "AVAILABLE": ("AVAILABLE", "BLOCKED"),
        "BLOCKED": ("AVAILABLE", "BLOCKED"),
        "OCCUPIED": ("CLEANING",),
        "CLEANING": ("AVAILABLE", "CLEANING"),
    }
    if status not in allowed.get(bed.status, ()):
        if bed.status == "OCCUPIED":
            raise HTTPException(status_code=400, detail="Bed is occupied — vacate it first")
        raise HTTPException(status_code=400, detail=f"Cannot move bed from {bed.status} to {status}")
    if bed.status == "CLEANING" and status == "AVAILABLE":
        bed.student_id = None  # cleaned and ready — drop the previous occupant link
    bed.status = status
    db.commit()
    return {"id": bed.id, "label": bed.label, "status": bed.status, "student_id": bed.student_id}


@app.post("/beds/{bed_id}/assign")
def assign_bed(bed_id: int, data: BedAssign, db: Session = Depends(get_db),
               user: AppUser = Depends(require_modules("admin", "exceptions"))):
    bed = db.query(Bed).filter(Bed.id == bed_id).first()
    if not bed:
        raise HTTPException(status_code=404, detail="Bed not found")
    if bed.status != "AVAILABLE":
        raise HTTPException(status_code=400, detail="Bed is not available")
    student = db.query(Student).filter(Student.id == data.student_id).first()
    if not student:
        raise HTTPException(status_code=400, detail="Student not found")
    if db.query(Bed).filter(Bed.student_id == student.id).first():
        raise HTTPException(status_code=400, detail="Student already occupies another bed")
    room = db.query(Room).filter(Room.id == bed.room_id).first()
    bed.status = "OCCUPIED"
    bed.student_id = student.id
    if room:
        student.room_number = room.room_number
        student.property_id = room.property_id
    db.commit()
    return room_payload(room, db) if room else {"message": "Assigned"}


@app.post("/beds/{bed_id}/vacate")
def vacate_bed(bed_id: int, db: Session = Depends(get_db),
               user: AppUser = Depends(require_modules("admin", "exceptions"))):
    bed = db.query(Bed).filter(Bed.id == bed_id).first()
    if not bed:
        raise HTTPException(status_code=404, detail="Bed not found")
    bed.status = "AVAILABLE"
    bed.student_id = None
    db.commit()
    return {"message": f"Bed {bed.label} vacated"}


# ================= PHASE 6A: ALLOTMENTS & ADMISSIONS =================

WORDS_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
              "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
              "Seventeen", "Eighteen", "Nineteen"]
WORDS_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _words_below_100(n: int) -> str:
    if n < 20:
        return WORDS_ONES[n]
    return (WORDS_TENS[n // 10] + " " + WORDS_ONES[n % 10]).strip()


def _words_below_1000(n: int) -> str:
    if n < 100:
        return _words_below_100(n)
    rem = n % 100
    out = WORDS_ONES[n // 100] + " Hundred"
    if rem:
        out += " " + _words_below_100(rem)
    return out


def amount_in_words(amount: int) -> str:
    """₹ integer to Indian-English words, e.g. 12000 -> "Rupees Twelve Thousand Only"."""
    n = int(amount or 0)
    if n <= 0:
        return "Rupees Zero Only"
    parts = []
    for divisor, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand")):
        chunk, n = divmod(n, divisor)
        if chunk:
            parts.append(_words_below_1000(chunk) + " " + name)
    if n:
        parts.append(_words_below_1000(n))
    return "Rupees " + " ".join(parts) + " Only"


def write_allotment_audit(db, allotment_id: int, action: str, user: AppUser, note: str | None = None):
    db.add(AllotmentAudit(allotment_id=allotment_id, action=action,
                          actor_id=user.id if user else None,
                          actor_name=user.name if user else None, note=note))


def allotment_payload(a: Allotment, db: Session, with_audit: bool = False) -> dict:
    prop = db.query(Property).filter(Property.id == a.property_id).first()
    room = db.query(Room).filter(Room.id == a.room_id).first()
    bed = db.query(Bed).filter(Bed.id == a.bed_id).first()
    ground = db.query(Staff).filter(Staff.id == a.ground_staff_id).first() if a.ground_staff_id else None
    creator = db.query(AppUser).filter(AppUser.id == a.created_by).first()
    approver = db.query(AppUser).filter(AppUser.id == a.approved_by).first() if a.approved_by else None
    verifier = db.query(AppUser).filter(AppUser.id == a.payment_verified_by).first() if a.payment_verified_by else None
    data = {
        "id": a.id, "organization_id": a.organization_id, "property_id": a.property_id,
        "room_id": a.room_id, "bed_id": a.bed_id,
        "student_name": a.student_name, "student_phone": a.student_phone,
        "negotiated_total": a.negotiated_total, "booking_amount": a.booking_amount,
        "start_date": a.start_date, "end_date": a.end_date,
        "installments": json.loads(a.installments or "[]"),
        "ad_sl_no": a.ad_sl_no, "admission_no": a.admission_no,
        "ground_staff_id": a.ground_staff_id, "ground_staff_name": ground.name if ground else None,
        "status": a.status, "correction_note": a.correction_note,
        "created_by": a.created_by, "created_by_name": creator.name if creator else None,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "approved_by": a.approved_by, "approved_by_name": approver.name if approver else None,
        "approved_at": a.approved_at.isoformat() if a.approved_at else None,
        "payment_verified_by": a.payment_verified_by,
        "payment_verified_by_name": verifier.name if verifier else None,
        "payment_verified_at": a.payment_verified_at.isoformat() if a.payment_verified_at else None,
        "app_user_id": a.app_user_id, "student_id": a.student_id,
        "property_name": prop.name if prop else None,
        "room_number": room.room_number if room else None,
        "bed_label": bed.label if bed else None,
        "form_data": json.loads(a.form_data) if a.form_data else None,
    }
    if with_audit:
        rows = db.query(AllotmentAudit).filter(AllotmentAudit.allotment_id == a.id).order_by(AllotmentAudit.id).all()
        data["audit"] = [{"id": r.id, "action": r.action, "actor_id": r.actor_id,
                          "actor_name": r.actor_name, "note": r.note,
                          "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]
    return data


def get_org_allotment(allotment_id: int, user: AppUser, db: Session) -> Allotment:
    a = db.query(Allotment).filter(Allotment.id == allotment_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Allotment not found")
    if a.organization_id != user.organization_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return a


@app.post("/allotments")
def create_allotment(data: AllotmentCreate, db: Session = Depends(get_db),
                     user: AppUser = Depends(require_modules("admin", "allotment-create"))):
    """Admin/intern reserves a bed for a negotiated admission; creates the staged applicant login."""
    prop = db.query(Property).filter(Property.id == data.property_id).first()
    if not prop or prop.organization_id != user.organization_id:
        raise HTTPException(status_code=400, detail="Building not found in your organization")
    room = db.query(Room).filter(Room.id == data.room_id, Room.property_id == prop.id).first()
    if not room:
        raise HTTPException(status_code=400, detail="Room not found in this building")
    bed = db.query(Bed).filter(Bed.id == data.bed_id, Bed.room_id == room.id).first()
    if not bed:
        raise HTTPException(status_code=400, detail="Bed not found in this room")
    if bed.status != "AVAILABLE":
        raise HTTPException(status_code=400, detail=f"Bed {bed.label} is {bed.status} — only AVAILABLE beds can be allotted")
    if data.ground_staff_id is not None:
        ground = db.query(Staff).filter(Staff.id == data.ground_staff_id,
                                        Staff.organization_id == user.organization_id).first()
        if not ground:
            raise HTTPException(status_code=400, detail="Ground staff not found in your organization")
    last = db.query(Allotment).filter(Allotment.organization_id == user.organization_id)\
        .order_by(Allotment.ad_sl_no.desc()).first()
    ad_sl_no = (last.ad_sl_no if last else 0) + 1
    a = Allotment(
        organization_id=user.organization_id, property_id=prop.id, room_id=room.id, bed_id=bed.id,
        student_name=data.student_name.strip(), student_phone=data.student_phone,
        negotiated_total=data.negotiated_total, booking_amount=data.booking_amount,
        start_date=data.start_date, end_date=data.end_date,
        installments=json.dumps([i.dict() for i in data.installments]),
        ad_sl_no=ad_sl_no, admission_no=f"ADM-{user.organization_id}-{ad_sl_no:04d}",
        ground_staff_id=data.ground_staff_id, status="RESERVED", created_by=user.id,
    )
    db.add(a)
    db.commit()
    db.refresh(a)
    bed.status = "RESERVED"
    credentials = create_login(db, name=data.student_name, role="applicant",
                               link_field="allotment_id", link_id=a.id,
                               property_id=prop.id, organization_id=user.organization_id)
    applicant = db.query(AppUser).filter(AppUser.allotment_id == a.id).first()
    a.app_user_id = applicant.id if applicant else None
    write_allotment_audit(db, a.id, "created", user)
    db.commit()
    return {**allotment_payload(a, db), "credentials": credentials}


@app.get("/allotments")
def list_allotments(property_id: int | None = None, status: str | None = None,
                    db: Session = Depends(get_db),
                    user: AppUser = Depends(require_modules("admin", "allotment-create", "exceptions"))):
    query = db.query(Allotment).filter(Allotment.organization_id == user.organization_id)
    if property_id is not None:
        query = query.filter(Allotment.property_id == property_id)
    if status:
        query = query.filter(Allotment.status == status.upper())
    return [allotment_payload(a, db) for a in query.order_by(Allotment.id.desc()).all()]


@app.get("/allotments/{allotment_id}")
def get_allotment(allotment_id: int, db: Session = Depends(get_db),
                  user: AppUser = Depends(require_user)):
    a = db.query(Allotment).filter(Allotment.id == allotment_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Allotment not found")
    roles = user_roles(user, db)
    is_staff_side = bool(roles & {"admin", "management", "intern"}) and a.organization_id == user.organization_id
    is_applicant = a.app_user_id == user.id or user.allotment_id == a.id
    if not (is_staff_side or is_applicant):
        raise HTTPException(status_code=403, detail="Forbidden")
    return allotment_payload(a, db, with_audit=True)


@app.get("/my/allotment")
def my_allotment(db: Session = Depends(get_db),
                 user: AppUser = Depends(require_modules("admission", "my-documents"))):
    a = db.query(Allotment).filter(Allotment.id == user.allotment_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="No allotment linked to this login")
    data = allotment_payload(a, db)
    if not a.form_data:
        data["suggested_amount_in_words"] = amount_in_words(a.negotiated_total)
    return data


@app.post("/my/allotment/submit")
def submit_admission_form(form: AdmissionFormSubmit, db: Session = Depends(get_db),
                          user: AppUser = Depends(require_modules("admission", "my-documents"))):
    a = db.query(Allotment).filter(Allotment.id == user.allotment_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="No allotment linked to this login")
    if a.status not in ("RESERVED", "SENT_BACK"):
        raise HTTPException(status_code=400, detail=f"Form cannot be submitted in status {a.status}")
    if form.admission_type not in ("New", "Renewal"):
        raise HTTPException(status_code=400, detail="Admission type must be New or Renewal")
    if form.payment_mode not in PAYMENT_MODES:
        raise HTTPException(status_code=400, detail=f"Payment mode must be one of {', '.join(PAYMENT_MODES)}")
    for field_name, value in form.dict().items():
        if field_name in ("remarks", "payment_ref_no"):
            continue
        if value is None or not str(value).strip():
            raise HTTPException(status_code=400, detail=f"{field_name.replace('_', ' ')} is required")
    a.form_data = json.dumps(form.dict())
    a.status = "FORM_SUBMITTED"
    write_allotment_audit(db, a.id, "submitted", user)
    db.commit()
    return allotment_payload(a, db)


def create_booking_receipt(db: Session, a: Allotment, *, received_by: str) -> None:
    """Bill the booking amount's receipt (idempotent — one per allotment).
    The payment details come from the admission form's payment section, which
    the student must fill before submitting — so approval means it was paid."""
    existing = db.query(Receipt).filter(Receipt.allotment_id == a.id,
                                      Receipt.channel == "BOOKING").first()
    if existing:
        return
    form = json.loads(a.form_data) if a.form_data else {}
    create_receipt(
        db,
        organization_id=a.organization_id, property_id=a.property_id,
        student_id=a.student_id,  # NULL if billed before approval
        label=f"Booking Amount — {a.admission_no}",
        amount=a.booking_amount,
        payment_mode=form.get("payment_mode") or "Cash",
        payment_date=form.get("payment_date") or date.today().isoformat(),
        channel="BOOKING", received_by=received_by,
        allotment_id=a.id, room_id=a.room_id, bed_id=a.bed_id,
    )


@app.post("/allotments/{allotment_id}/approve")
def approve_allotment(allotment_id: int, db: Session = Depends(get_db),
                      user: AppUser = Depends(require_modules("admin"))):
    a = get_org_allotment(allotment_id, user, db)
    if a.status != "FORM_SUBMITTED":
        raise HTTPException(status_code=400, detail="Only a submitted form can be approved")
    room = db.query(Room).filter(Room.id == a.room_id).first()
    bed = db.query(Bed).filter(Bed.id == a.bed_id).first()
    form = json.loads(a.form_data) if a.form_data else {}
    student = Student(property_id=a.property_id,
                      name=(form.get("student_name") or a.student_name).strip(),
                      room_number=room.room_number if room else "")
    db.add(student)
    db.flush()
    if bed:
        bed.status = "BOOKED"
        bed.student_id = student.id
    a.student_id = student.id
    a.status = "APPROVED"
    a.approved_by = user.id
    a.approved_at = datetime.utcnow()
    applicant = db.query(AppUser).filter(AppUser.id == a.app_user_id).first()
    if applicant:
        applicant.roles = "student"
        applicant.student_id = student.id  # allotment_id stays, so the admission page remains reachable
    # Phase 6B: one fee record per installment from the approved allotment
    installments = json.loads(a.installments or "[]")
    n = len(installments)
    for i, inst in enumerate(installments, start=1):
        db.add(FeeRecord(organization_id=a.organization_id, property_id=a.property_id,
                         student_id=student.id,
                         label=f"Installment {i} of {n} — {a.admission_no}",
                         amount=int(inst["amount"]), due_date=inst["due_date"],
                         status="PENDING", allotment_id=a.id, installment_no=i))
    # the booking amount is paid with the form — bill its receipt at approval,
    # like every other payment (idempotent with verify-payment)
    create_booking_receipt(db, a, received_by=user.name)
    write_allotment_audit(db, a.id, "approved", user)
    db.commit()
    return allotment_payload(a, db)


@app.post("/allotments/{allotment_id}/send-back")
def send_back_allotment(allotment_id: int, data: SendBackInput, db: Session = Depends(get_db),
                        user: AppUser = Depends(require_modules("admin"))):
    a = get_org_allotment(allotment_id, user, db)
    if a.status != "FORM_SUBMITTED":
        raise HTTPException(status_code=400, detail="Only a submitted form can be sent back")
    a.status = "SENT_BACK"
    a.correction_note = data.note
    write_allotment_audit(db, a.id, "sent_back", user, note=data.note)
    db.commit()
    return allotment_payload(a, db)


@app.post("/allotments/{allotment_id}/cancel")
def cancel_allotment(allotment_id: int, data: CancelInput, db: Session = Depends(get_db),
                     user: AppUser = Depends(require_modules("admin"))):
    a = get_org_allotment(allotment_id, user, db)
    if a.status == "CANCELLED":
        raise HTTPException(status_code=400, detail="Allotment is already cancelled")
    was_approved = a.status == "APPROVED"
    bed = db.query(Bed).filter(Bed.id == a.bed_id).first()
    if bed and bed.status in ("RESERVED", "BOOKED"):
        bed.status = "AVAILABLE"
        bed.student_id = None
    a.status = "CANCELLED"
    if was_approved:
        # approved booking cancelled before check-in: keep the student record but deactivate it
        student = db.query(Student).filter(Student.id == a.student_id).first()
        if student:
            student.active = "inactive"
    applicant = db.query(AppUser).filter(AppUser.id == a.app_user_id).first()
    if applicant:
        applicant.active = "inactive"
    # Phase 6B: void unpaid installment fee records created from this allotment
    for fee in db.query(FeeRecord).filter(FeeRecord.allotment_id == a.id,
                                          FeeRecord.status == "PENDING").all():
        fee.status = "VOID"
    write_allotment_audit(db, a.id, "cancelled", user, note=data.note)
    db.commit()
    return allotment_payload(a, db)


@app.post("/allotments/{allotment_id}/verify-payment")
def verify_allotment_payment(allotment_id: int, db: Session = Depends(get_db),
                             user: AppUser = Depends(require_modules("admin", "exceptions"))):
    a = get_org_allotment(allotment_id, user, db)
    a.payment_verified_by = user.id
    a.payment_verified_at = datetime.utcnow()
    write_allotment_audit(db, a.id, "payment_verified", user)
    # Phase 6B: the verified booking amount gets its own receipt (idempotent)
    create_booking_receipt(db, a, received_by=user.name)
    db.commit()
    return allotment_payload(a, db)


@app.post("/allotments/{allotment_id}/check-in")
def check_in_allotment(allotment_id: int, db: Session = Depends(get_db),
                       user: AppUser = Depends(require_user)):
    """Move-in: bed BOOKED -> OCCUPIED; unlocks the student's attendance/complaint modules."""
    a = db.query(Allotment).filter(Allotment.id == allotment_id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Allotment not found")
    roles = user_roles(user, db)
    is_admin = "admin" in roles and a.organization_id == user.organization_id
    is_warden = "warden" in roles and user.property_id == a.property_id
    if not (is_admin or is_warden):
        raise HTTPException(status_code=403, detail="Forbidden")
    if a.status != "APPROVED":
        raise HTTPException(status_code=400, detail=f"Only an APPROVED allotment can be checked in (now {a.status})")
    bed = db.query(Bed).filter(Bed.id == a.bed_id).first()
    if not bed or bed.status != "BOOKED":
        raise HTTPException(status_code=400, detail="Bed is not BOOKED for this allotment")
    bed.status = "OCCUPIED"  # student_id already set at approval
    write_allotment_audit(db, a.id, "checked_in", user)
    db.commit()
    return allotment_payload(a, db)


# ================= PHASE 6B: FEES, PAYMENTS & RECEIPTS =================

def _pdf_escape(text) -> str:
    return str(text).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _inr_grouped(n: int) -> str:
    """Indian digit grouping: 45000 -> '45,000' (₹ itself isn't in the base PDF fonts)."""
    s = str(int(n or 0))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def receipt_display_no(r: Receipt) -> str:
    return f"R-{r.organization_id}-{r.receipt_no:05d}"


def generate_receipt_pdf(receipt: Receipt, org_name: str, student_name: str,
                         building: str, room_label: str, bed_label: str) -> str:
    """Hand-rolled minimal single-page A4 PDF receipt (no dependencies).

    Writes uploads/receipts/receipt_{org}_{no}.pdf and returns the path.
    """
    os.makedirs(RECEIPT_DIR, exist_ok=True)
    location = " — ".join(x for x in [building,
                                      f"Room {room_label}" if room_label else "",
                                      f"Bed {bed_label}" if bed_label else ""] if x)
    ops = []

    def text(x, y, size, s, bold=False):
        ops.append(f"BT /{'F2' if bold else 'F1'} {size} Tf {x} {y} Td ({_pdf_escape(s)}) Tj ET")

    text(60, 786, 18, org_name, bold=True)
    text(470, 786, 14, "NESTUP", bold=True)
    text(60, 762, 13, "FEE RECEIPT", bold=True)
    ops.append("1 w 60 748 m 535 748 l S")
    y = 722
    for label, value in [
        ("Receipt No:", receipt_display_no(receipt)),
        ("Date:", receipt.payment_date),
        ("Received From:", student_name),
        ("Building / Room / Bed:", location or "-"),
        ("Particulars:", receipt.label),
        ("Amount:", f"Rs. {_inr_grouped(receipt.amount)}"),
        ("Amount in Words:", amount_in_words(receipt.amount)),
        ("Payment Mode:", f"{receipt.payment_mode} ({receipt.channel})"),
        ("Received By:", receipt.received_by),
    ]:
        text(60, y, 11, label, bold=True)
        text(210, y, 11, value)
        y -= 20
    ops.append("0.5 w 60 90 m 535 90 l S")
    text(60, 72, 9, "This is a computer-generated receipt and does not require a signature.")
    text(60, 58, 9, "Powered by NESTUP - hostel operations, simplified.")
    # cp1252 covers the em-dash used in labels; anything else degrades to '?'
    content_bytes = "\n".join(ops).encode("cp1252", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Length " + str(len(content_bytes)).encode() + b" >>\nstream\n" + content_bytes + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    path = os.path.join(RECEIPT_DIR, f"receipt_{receipt.organization_id}_{receipt.receipt_no}.pdf")
    with open(path, "wb") as f:
        f.write(bytes(out))
    return path


def create_receipt(db: Session, *, organization_id: int, property_id: int | None = None,
                   student_id: int | None = None, label: str, amount: int,
                   payment_mode: str, payment_date: str, channel: str, received_by: str,
                   fee_record_id: int | None = None, allotment_id: int | None = None,
                   room_id: int | None = None, bed_id: int | None = None) -> Receipt:
    """Create a receipt with the next per-org number (MAX+1 in the same commit —
    SQLite is single-writer, so no gaps/duplicates) and generate its PDF."""
    last = db.query(Receipt).filter(Receipt.organization_id == organization_id)\
        .order_by(Receipt.receipt_no.desc()).first()
    receipt = Receipt(organization_id=organization_id,
                      receipt_no=(last.receipt_no if last else 0) + 1,
                      fee_record_id=fee_record_id, allotment_id=allotment_id,
                      student_id=student_id, label=label, amount=amount,
                      payment_mode=payment_mode, payment_date=payment_date,
                      channel=channel, received_by=received_by, pdf_path="")
    db.add(receipt)
    db.flush()
    org = db.query(Organization).filter(Organization.id == organization_id).first()
    student = db.query(Student).filter(Student.id == student_id).first() if student_id else None
    prop = db.query(Property).filter(Property.id == property_id).first() if property_id else None
    if not prop and student:
        prop = db.query(Property).filter(Property.id == student.property_id).first()
    room = db.query(Room).filter(Room.id == room_id).first() if room_id else None
    bed = db.query(Bed).filter(Bed.id == bed_id).first() if bed_id else None
    if not bed and student:
        bed = db.query(Bed).filter(Bed.student_id == student.id).first()
        if bed and not room:
            room = db.query(Room).filter(Room.id == bed.room_id).first()
    receipt.pdf_path = generate_receipt_pdf(
        receipt, org.name if org else "", student.name if student else "—",
        prop.name if prop else "", room.room_number if room else "", bed.label if bed else "")
    db.commit()
    db.refresh(receipt)
    return receipt


def receipt_payload(r: Receipt, db: Session) -> dict:
    student = db.query(Student).filter(Student.id == r.student_id).first() if r.student_id else None
    prop = None
    if r.fee_record_id:
        fee = db.query(FeeRecord).filter(FeeRecord.id == r.fee_record_id).first()
        if fee:
            prop = db.query(Property).filter(Property.id == fee.property_id).first()
    if not prop and r.allotment_id:
        a = db.query(Allotment).filter(Allotment.id == r.allotment_id).first()
        if a:
            prop = db.query(Property).filter(Property.id == a.property_id).first()
    if not prop and student:
        prop = db.query(Property).filter(Property.id == student.property_id).first()
    return {
        "id": r.id, "receipt_no": r.receipt_no, "receipt_display": receipt_display_no(r),
        "organization_id": r.organization_id, "property_id": prop.id if prop else None,
        "fee_record_id": r.fee_record_id, "allotment_id": r.allotment_id,
        "student_id": r.student_id, "student": student.name if student else None,
        "building": prop.name if prop else None,
        "label": r.label, "amount": r.amount, "payment_mode": r.payment_mode,
        "payment_date": r.payment_date, "channel": r.channel, "received_by": r.received_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


def proof_payload(p: PaymentProof, db: Session) -> dict:
    student = db.query(Student).filter(Student.id == p.student_id).first()
    fee = db.query(FeeRecord).filter(FeeRecord.id == p.fee_record_id).first()
    prop = db.query(Property).filter(Property.id == fee.property_id).first() if fee else None
    return {
        "id": p.id, "fee_record_id": p.fee_record_id, "student_id": p.student_id,
        "student": student.name if student else f"#{p.student_id}",
        "building": prop.name if prop else None,
        "fee_label": fee.label if fee else None, "amount": fee.amount if fee else None,
        "utr": p.utr, "status": p.status, "review_note": p.review_note,
        "reviewed_by": p.reviewed_by,
        "reviewed_at": p.reviewed_at.isoformat() if p.reviewed_at else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def get_org_fee(fee_id: int, user: AppUser, db: Session) -> FeeRecord:
    fee = db.query(FeeRecord).filter(FeeRecord.id == fee_id).first()
    if not fee:
        raise HTTPException(status_code=404, detail="Fee record not found")
    if fee.organization_id != user.organization_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return fee


@app.patch("/fee-records/{fee_id}")
def update_fee_record(fee_id: int, update: FeeRecordUpdate, db: Session = Depends(get_db),
                      user: AppUser = Depends(require_modules("admin"))):
    """Edit amount/due date/label — only before the first payment against the allotment."""
    fee = get_org_fee(fee_id, user, db)
    if fee.status != "PENDING":
        raise HTTPException(status_code=400, detail="Only PENDING fee records can be edited")
    if fee.allotment_id is not None:
        locked = db.query(Receipt).filter(Receipt.allotment_id == fee.allotment_id).first()
    else:
        locked = db.query(Receipt).filter(Receipt.fee_record_id == fee.id).first()
    if locked:
        raise HTTPException(status_code=400, detail="Fee records are locked once a receipt exists for this allotment")
    for key, value in {k: v for k, v in update.dict().items() if v is not None}.items():
        setattr(fee, key, value)
    db.commit()
    db.refresh(fee)
    return row_to_dict(fee)


@app.post("/fee-records/{fee_id}/pay-office")
def pay_fee_office(fee_id: int, data: OfficePaymentInput, db: Session = Depends(get_db),
                   user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Admin/management records a physical (cash/UPI-at-desk) payment -> instant receipt."""
    fee = get_org_fee(fee_id, user, db)
    if fee.status != "PENDING":
        raise HTTPException(status_code=400, detail=f"Fee is {fee.status} — only PENDING fees can be paid")
    if data.payment_mode not in PAYMENT_MODES:
        raise HTTPException(status_code=400, detail=f"Payment mode must be one of {', '.join(PAYMENT_MODES)}")
    paid_date = data.payment_date or date.today().isoformat()
    fee.status = "PAID"
    fee.paid_date = paid_date
    receipt = create_receipt(
        db,
        organization_id=fee.organization_id, property_id=fee.property_id,
        student_id=fee.student_id, label=fee.label, amount=fee.amount,
        payment_mode=data.payment_mode, payment_date=paid_date,
        channel="OFFICE", received_by=user.name,
        fee_record_id=fee.id, allotment_id=fee.allotment_id,
    )
    return {"fee": row_to_dict(fee), "receipt": receipt_payload(receipt, db)}


@app.post("/fee-records/{fee_id}/pay-online")
async def pay_fee_online(fee_id: int, file: UploadFile = File(...), utr: str = Form(...),
                         db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    """Student uploads a payment screenshot + UTR; admin verifies it one-tap later."""
    fee = db.query(FeeRecord).filter(FeeRecord.id == fee_id).first()
    if not fee:
        raise HTTPException(status_code=404, detail="Fee record not found")
    if not user.student_id or user.student_id != fee.student_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    if fee.status != "PENDING":
        raise HTTPException(status_code=400, detail=f"Fee is {fee.status} — only PENDING fees can be paid")
    if db.query(PaymentProof).filter(PaymentProof.fee_record_id == fee.id,
                                     PaymentProof.status == "PENDING").first():
        raise HTTPException(status_code=400, detail="A payment proof is already awaiting verification")
    if not utr.strip():
        raise HTTPException(status_code=400, detail="UTR / transaction ID is required")
    ext = os.path.splitext(file.filename or "")[1].lower() or ".bin"
    filename = f"proof_{uuid.uuid4().hex}{ext}"
    with open(os.path.join(PROOF_UPLOAD_DIR, filename), "wb") as f:
        f.write(await file.read())
    proof = PaymentProof(organization_id=fee.organization_id, fee_record_id=fee.id,
                         student_id=fee.student_id, utr=utr.strip(),
                         screenshot_path=f"uploads/payment_proofs/{filename}")
    db.add(proof)
    db.commit()
    db.refresh(proof)
    return proof_payload(proof, db)


@app.get("/payment-proofs")
def list_payment_proofs(status: str = "PENDING", db: Session = Depends(get_db),
                        user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Verification queue of online payment proofs, scoped to the user's org."""
    query = db.query(PaymentProof).filter(PaymentProof.organization_id == user.organization_id)
    if status:
        query = query.filter(PaymentProof.status == status.upper())
    return [proof_payload(p, db) for p in query.order_by(PaymentProof.id.desc()).all()]


@app.get("/payment-proofs/{proof_id}/screenshot")
def get_proof_screenshot(proof_id: int, db: Session = Depends(get_db),
                         user: AppUser = Depends(require_user)):
    """Same scoping as documents: the student owner or admin/management of that org."""
    proof = db.query(PaymentProof).filter(PaymentProof.id == proof_id).first()
    if not proof:
        raise HTTPException(status_code=404, detail="Payment proof not found")
    roles = user_roles(user, db)
    is_owner = user.student_id is not None and user.student_id == proof.student_id
    is_reviewer = bool(roles & {"admin", "management"}) and proof.organization_id == user.organization_id
    if not (is_owner or is_reviewer):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not os.path.exists(proof.screenshot_path):
        raise HTTPException(status_code=404, detail="File missing on disk")
    return FileResponse(proof.screenshot_path)


def _get_org_proof(proof_id: int, user: AppUser, db: Session) -> PaymentProof:
    proof = db.query(PaymentProof).filter(PaymentProof.id == proof_id).first()
    if not proof:
        raise HTTPException(status_code=404, detail="Payment proof not found")
    if proof.organization_id != user.organization_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return proof


@app.post("/payment-proofs/{proof_id}/verify")
def verify_payment_proof(proof_id: int, db: Session = Depends(get_db),
                         user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """One-tap verify: proof VERIFIED, fee PAID, receipt issued."""
    proof = _get_org_proof(proof_id, user, db)
    if proof.status != "PENDING":
        raise HTTPException(status_code=400, detail=f"Proof is already {proof.status}")
    fee = db.query(FeeRecord).filter(FeeRecord.id == proof.fee_record_id).first()
    if not fee or fee.status != "PENDING":
        raise HTTPException(status_code=400, detail="The linked fee is no longer pending")
    proof.status = "VERIFIED"
    proof.reviewed_by = user.id
    proof.reviewed_at = datetime.utcnow()
    fee.status = "PAID"
    fee.paid_date = date.today().isoformat()
    receipt = create_receipt(
        db,
        organization_id=fee.organization_id, property_id=fee.property_id,
        student_id=fee.student_id, label=fee.label, amount=fee.amount,
        payment_mode="UPI", payment_date=fee.paid_date,
        channel="ONLINE", received_by=user.name,
        fee_record_id=fee.id, allotment_id=fee.allotment_id,
    )
    return {"proof": proof_payload(proof, db), "fee": row_to_dict(fee),
            "receipt": receipt_payload(receipt, db)}


@app.post("/payment-proofs/{proof_id}/reject")
def reject_payment_proof(proof_id: int, data: ProofRejectInput, db: Session = Depends(get_db),
                         user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Reject with a note — the student may re-upload."""
    proof = _get_org_proof(proof_id, user, db)
    if proof.status != "PENDING":
        raise HTTPException(status_code=400, detail=f"Proof is already {proof.status}")
    proof.status = "REJECTED"
    proof.review_note = data.note
    proof.reviewed_by = user.id
    proof.reviewed_at = datetime.utcnow()
    db.commit()
    return proof_payload(proof, db)


@app.get("/receipts")
def list_receipts(property_id: int | None = None, q: str | None = None,
                  db: Session = Depends(get_db),
                  user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """All receipts of the user's org; q matches the receipt number or student name."""
    rows = [receipt_payload(r, db) for r in db.query(Receipt).filter(
        Receipt.organization_id == user.organization_id).order_by(Receipt.id.desc()).all()]
    if property_id is not None:
        rows = [r for r in rows if r["property_id"] == property_id]
    if q:
        needle = q.strip().lower()
        rows = [r for r in rows if needle in r["receipt_display"].lower()
                or (r["student"] and needle in r["student"].lower())]
    return rows


@app.get("/my/receipts")
def my_receipts(db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    """The student's own receipts — never anyone else's."""
    if not user.student_id:
        return []
    rows = db.query(Receipt).filter(Receipt.student_id == user.student_id,
                                    Receipt.organization_id == user.organization_id)\
        .order_by(Receipt.id.desc()).all()
    return [receipt_payload(r, db) for r in rows]


@app.get("/receipts/{receipt_id}/pdf")
def get_receipt_pdf(receipt_id: int, db: Session = Depends(get_db),
                    user: AppUser = Depends(require_user)):
    """Serves the receipt PDF to the student owner or admin/management of that org."""
    r = db.query(Receipt).filter(Receipt.id == receipt_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Receipt not found")
    roles = user_roles(user, db)
    is_owner = user.student_id is not None and r.student_id == user.student_id
    is_reviewer = bool(roles & {"admin", "management"}) and r.organization_id == user.organization_id
    if not (is_owner or is_reviewer):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not r.pdf_path or not os.path.exists(r.pdf_path):
        raise HTTPException(status_code=404, detail="PDF missing on disk")
    return FileResponse(r.pdf_path, media_type="application/pdf",
                        filename=f"{receipt_display_no(r)}.pdf")


@app.get("/admin/fees/dashboard")
def admin_fees_dashboard(property_id: int | None = None, db: Session = Depends(get_db),
                         user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Per-building collected/pending/overdue, defaulters, fee rows and the proof queue."""
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    prop_names = {p.id: p.name for p in props}
    records = db.query(FeeRecord).filter(FeeRecord.property_id.in_(prop_names.keys()),
                                         FeeRecord.status != "VOID").all()
    students = {s.id: s for s in db.query(Student).filter(
        Student.property_id.in_(prop_names.keys())).all()}
    today = date.today()
    today_iso = today.isoformat()
    pending_proof_fees = {p.fee_record_id for p in db.query(PaymentProof).filter(
        PaymentProof.organization_id == user.organization_id,
        PaymentProof.status == "PENDING").all()}
    buildings = []
    for p in props:
        recs = [r for r in records if r.property_id == p.id]
        buildings.append({
            "property_id": p.id, "building": p.name,
            "collected": sum(r.amount for r in recs if r.status == "PAID"),
            "pending": sum(r.amount for r in recs if r.status == "PENDING" and r.due_date >= today_iso),
            "overdue": sum(r.amount for r in recs if r.status == "PENDING" and r.due_date < today_iso),
        })
    rows = []
    defaulters = []
    for r in records:
        student = students.get(r.student_id)
        student_name = student.name if student else f"#{r.student_id}"
        derived = "PAID" if r.status == "PAID" else ("OVERDUE" if r.due_date < today_iso else "PENDING")
        rows.append({
            "id": r.id, "student": student_name, "building": prop_names.get(r.property_id),
            "room": student.room_number if student else "—", "label": r.label,
            "amount": r.amount, "due_date": r.due_date, "status": derived,
            "paid_date": r.paid_date, "pending_proof": r.id in pending_proof_fees,
        })
        if derived == "OVERDUE":
            defaulters.append({
                "student": student_name, "building": prop_names.get(r.property_id),
                "label": r.label, "amount": r.amount, "due_date": r.due_date,
                "days_overdue": (today - date.fromisoformat(r.due_date)).days,
            })
    rows.sort(key=lambda r: (r["building"] or "", r["due_date"]))
    defaulters.sort(key=lambda d: d["days_overdue"], reverse=True)
    proofs = db.query(PaymentProof).filter(PaymentProof.organization_id == user.organization_id,
                                           PaymentProof.status == "PENDING")\
        .order_by(PaymentProof.id.desc()).all()
    return {"buildings": buildings, "defaulters": defaulters, "records": rows,
            "proofs": [proof_payload(p, db) for p in proofs]}


@app.get("/my/fees")
def my_fees(db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    """The student's own fee position: total agreed, what was paid when, next due.
    Every payment bills a receipt, so 'paid' is the sum of the student's receipts.
    OVERDUE is derived, VOID is hidden."""
    fees = db.query(FeeRecord).filter(FeeRecord.student_id == user.student_id,
                                      FeeRecord.status != "VOID")\
        .order_by(FeeRecord.due_date).all() if user.student_id else []
    today = date.today()
    today_iso = today.isoformat()
    rows = []
    for f in fees:
        derived = "PAID" if f.status == "PAID" else ("OVERDUE" if f.due_date < today_iso else "PENDING")
        latest_proof = db.query(PaymentProof).filter(PaymentProof.fee_record_id == f.id)\
            .order_by(PaymentProof.id.desc()).first()
        rows.append({
            "id": f.id, "label": f.label, "amount": f.amount, "due_date": f.due_date,
            "status": derived, "paid_date": f.paid_date,
            "pending_proof": bool(latest_proof and latest_proof.status == "PENDING"),
            "proof_status": latest_proof.status if latest_proof else None,
            "proof_note": latest_proof.review_note if latest_proof else None,
        })
    receipts = db.query(Receipt).filter(Receipt.student_id == user.student_id)\
        .order_by(Receipt.id).all() if user.student_id else []
    payments = [{"id": r.id, "receipt_display": receipt_display_no(r), "label": r.label,
                 "amount": r.amount, "payment_date": r.payment_date,
                 "payment_mode": r.payment_mode} for r in receipts]
    allotment = db.query(Allotment).filter(Allotment.id == user.allotment_id).first() \
        if user.allotment_id else None
    # allotment student: the agreed total is the negotiated price (installments are
    # just its split); legacy student: fall back to the sum of fee records
    total = allotment.negotiated_total if allotment else sum(f.amount for f in fees)
    paid = sum(r.amount for r in receipts) if allotment else \
        sum(f.amount for f in fees if f.status == "PAID")
    next_due = None
    upcoming = [f for f in fees if f.status == "PENDING"]
    if upcoming:
        f = upcoming[0]
        next_due = {"label": f.label, "amount": f.amount, "due_date": f.due_date,
                    "days_left": (date.fromisoformat(f.due_date) - today).days}
    return {"rows": rows, "payments": payments,
            "summary": {"total": total, "paid": paid, "remaining": total - paid,
                        "next_due": next_due}}


# ---- Overdue escalation (fees ladder): reminder -> management -> admin ----
def run_fee_escalation(db: Session) -> int:
    """Fire due fee-escalation steps. Idempotent via fee_records.escalation_level."""
    today = date.today()
    fired = 0
    fees = db.query(FeeRecord).filter(FeeRecord.status == "PENDING").all()
    for fee in fees:
        try:
            due = date.fromisoformat(fee.due_date)
        except (ValueError, TypeError):
            continue
        days = (today - due).days  # >0 overdue, <0 days until due
        level = fee.escalation_level or ""
        student = db.query(Student).filter(Student.id == fee.student_id).first()
        prop = db.query(Property).filter(Property.id == fee.property_id).first()
        student_name = student.name if student else f"#{fee.student_id}"
        building = prop.name if prop else f"building #{fee.property_id}"
        if days == -3 and level == "":
            send_notification(
                recipient=f"student:{fee.student_id}",
                message=f"Reminder: {fee.label} of ₹{fee.amount} is due on {fee.due_date} (3 days left)")
            fee.escalation_level = "reminded"
            fired += 1
        elif days > 0 and level in ("", "reminded"):
            send_notification(
                recipient="management",
                message=f"Overdue installment: {student_name}, {building}, ₹{fee.amount}, {days} days overdue")
            fee.escalation_level = "management"
            fired += 1
        elif days >= 7 and level == "management":
            send_notification(
                recipient="admin",
                message=f"Overdue installment: {student_name}, {building}, ₹{fee.amount}, {days} days overdue — needs admin follow-up")
            fee.escalation_level = "admin"
            fired += 1
    db.commit()
    return fired


def fee_escalation_job():
    db = SessionLocal()
    try:
        run_fee_escalation(db)
    finally:
        db.close()


@app.post("/admin/run-fee-escalation")
def run_fee_escalation_now(db: Session = Depends(get_db),
                           user: AppUser = Depends(require_modules("admin"))):
    """Run the fee escalation ladder on demand (the scheduler also runs it daily at 09:17)."""
    fired = run_fee_escalation(db)
    return {"message": f"Fee escalation check complete, {fired} notification(s) sent"}


# ================= PHASE 6A: DOCUMENTS =================

@app.get("/document-categories")
def list_document_categories(db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    return db.query(DocumentCategory).filter(DocumentCategory.organization_id == user.organization_id).all()


@app.post("/document-categories")
def create_document_category(data: DocumentCategoryCreate, db: Session = Depends(get_db),
                             user: AppUser = Depends(require_modules("admin"))):
    cat = DocumentCategory(organization_id=user.organization_id, label=data.label.strip())
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


@app.delete("/document-categories/{category_id}")
def delete_document_category(category_id: int, db: Session = Depends(get_db),
                             user: AppUser = Depends(require_modules("admin"))):
    cat = db.query(DocumentCategory).filter(DocumentCategory.id == category_id,
                                            DocumentCategory.organization_id == user.organization_id).first()
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
    db.delete(cat)
    db.commit()
    return {"message": f"Category {category_id} deleted"}


def document_payload(doc: Document) -> dict:
    return {c.name: (v.isoformat() if isinstance(v, datetime) else v)
            for c in doc.__table__.columns for v in [getattr(doc, c.name)]}


@app.post("/documents/upload")
async def upload_document(file: UploadFile = File(...), category: str = Form(...),
                          allotment_id: int | None = Form(None),
                          db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    contents = await file.read()
    if len(contents) > DOC_MAX_BYTES:
        raise HTTPException(status_code=400, detail="File too large (max 10 MB)")
    ext = os.path.splitext(file.filename or "")[1].lower() or ".bin"
    filename = f"doc_{uuid.uuid4().hex}{ext}"
    with open(os.path.join(DOC_UPLOAD_DIR, filename), "wb") as f:
        f.write(contents)
    doc = Document(organization_id=user.organization_id, owner_user_id=user.id,
                   allotment_id=allotment_id if allotment_id is not None else user.allotment_id,
                   student_id=user.student_id, category=category.strip(),
                   file_path=f"uploads/documents/{filename}", original_name=file.filename)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return document_payload(doc)


@app.get("/my/documents")
def my_documents(db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    docs = db.query(Document).filter(Document.owner_user_id == user.id).order_by(Document.id.desc()).all()
    return [document_payload(d) for d in docs]


@app.get("/documents")
def list_documents(owner_user_id: int | None = None, allotment_id: int | None = None,
                   db: Session = Depends(get_db),
                   user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Admin/management only — strictly scoped to their own organization."""
    if owner_user_id is not None:
        owner = db.query(AppUser).filter(AppUser.id == owner_user_id).first()
        if not owner or owner.organization_id != user.organization_id:
            raise HTTPException(status_code=403, detail="Forbidden")
    if allotment_id is not None:
        allot = db.query(Allotment).filter(Allotment.id == allotment_id).first()
        if not allot or allot.organization_id != user.organization_id:
            raise HTTPException(status_code=403, detail="Forbidden")
    query = db.query(Document).filter(Document.organization_id == user.organization_id)
    if owner_user_id is not None:
        query = query.filter(Document.owner_user_id == owner_user_id)
    if allotment_id is not None:
        query = query.filter(Document.allotment_id == allotment_id)
    return [document_payload(d) for d in query.order_by(Document.id.desc()).all()]


@app.get("/documents/{document_id}/file")
def get_document_file(document_id: int, db: Session = Depends(get_db),
                      user: AppUser = Depends(require_user)):
    """Serves a document only to its owner or admin/management of the document's org."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    roles = user_roles(user, db)
    is_owner = doc.owner_user_id == user.id
    is_org_reviewer = bool(roles & {"admin", "management"}) and doc.organization_id == user.organization_id
    if not (is_owner or is_org_reviewer):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not os.path.exists(doc.file_path):
        raise HTTPException(status_code=404, detail="File missing on disk")
    return FileResponse(doc.file_path, filename=doc.original_name or os.path.basename(doc.file_path))


@app.post("/documents/{document_id}/review")
def review_document(document_id: int, data: DocumentReview, db: Session = Depends(get_db),
                    user: AppUser = Depends(require_modules("admin", "exceptions"))):
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc or doc.organization_id != user.organization_id:
        raise HTTPException(status_code=404, detail="Document not found")
    status = data.status.upper()
    if status not in ("VERIFIED", "REJECTED"):
        raise HTTPException(status_code=400, detail="Status must be VERIFIED or REJECTED")
    doc.status = status
    doc.review_note = data.note
    doc.reviewed_by = user.id
    doc.reviewed_at = datetime.utcnow()
    db.commit()
    return document_payload(doc)


# ---- Staff ----
@app.post("/staff")
def create_staff(staff: StaffCreate, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("admin"))):
    db_staff = Staff(**staff.dict())
    db.add(db_staff)
    db.commit()
    db.refresh(db_staff)
    credentials = create_login(db, name=db_staff.name, role="staff",
                               link_field="staff_id", link_id=db_staff.id,
                               property_id=db_staff.property_id,
                               organization_id=db_staff.organization_id)
    return {**person_payload(db_staff, "staff_id", db), "credentials": credentials}

@app.get("/staff")
def list_staff(property_id: int | None = None, organization_id: int | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    query = db.query(Staff)
    if property_id is not None:
        query = query.filter(Staff.property_id == property_id)
    if organization_id is not None:
        query = query.filter(Staff.organization_id == organization_id)
    return [person_payload(s, "staff_id", db) for s in query.all()]

@app.get("/staff/{staff_id}")
def get_staff(staff_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    staff = db.query(Staff).filter(Staff.id == staff_id).first()
    if not staff:
        return staff
    if not can_act_for_staff(user, staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    return staff


# ---- Task templates ----
@app.post("/task-templates")
def create_task_template(template: TaskTemplateCreate, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    data = template.dict()
    data["subitem_labels"] = json.dumps(data["subitem_labels"])
    db_template = TaskTemplate(**data)
    db.add(db_template)
    db.commit()
    db.refresh(db_template)
    return db_template

@app.get("/task-templates")
def list_task_templates(property_id: int | None = None, organization_id: int | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    query = db.query(TaskTemplate)
    if property_id is not None:
        query = query.filter(TaskTemplate.property_id == property_id)
    if organization_id is not None:
        query = query.filter(TaskTemplate.organization_id == organization_id)
    return query.all()

@app.post("/task-templates/{template_id}/pause")
def pause_task_template(template_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    template = db.query(TaskTemplate).filter(TaskTemplate.id == template_id).first()
    if not template:
        return {"message": "Template not found"}
    template.active = "paused" if template.active == "active" else "active"
    db.commit()
    db.refresh(template)
    return template

@app.post("/task-templates/generate")
def manual_generate(target_date: str | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    target = date.fromisoformat(target_date) if target_date else date.today()
    created = generate_instances_for_date(target, db)
    return {"message": f"Generated {created} task instances for {target.isoformat()}"}


# ---- Task instances / Today's Work feed ----
def instance_to_dict(instance, db: Session) -> dict:
    row = {c.name: getattr(instance, c.name) for c in instance.__table__.columns}
    template = db.query(TaskTemplate).filter(TaskTemplate.id == instance.template_id).first()
    row["photo_required"] = template.photo_required if template else "yes"
    row["photo_count"] = template.photo_count if template else 1
    row["urgent"] = template.urgent if template else "no"
    row["subitems"] = [
        {c.name: getattr(s, c.name) for c in s.__table__.columns}
        for s in db.query(TaskSubitem).filter(TaskSubitem.instance_id == instance.id).all()
    ]
    row["photos"] = [
        {c.name: getattr(p, c.name) for c in p.__table__.columns}
        for p in db.query(TaskPhoto).filter(TaskPhoto.instance_id == instance.id).all()
    ]
    return row

@app.get("/staff/{staff_id}/tasks")
def get_staff_tasks(staff_id: int, date: str, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    if not can_act_for_staff(user, staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    instances = db.query(TaskInstance).filter(
        TaskInstance.staff_id == staff_id, TaskInstance.date == date
    ).order_by(TaskInstance.schedule_time).all()
    return [instance_to_dict(i, db) for i in instances]

@app.post("/task-instances/{instance_id}/start")
def start_task(instance_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    instance = db.query(TaskInstance).filter(TaskInstance.id == instance_id).first()
    if not instance:
        return {"message": "Task not found"}
    if not can_act_for_staff(user, instance.staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    instance.status = "IN_PROGRESS"
    instance.started_at = datetime.utcnow()
    db.commit()
    db.refresh(instance)
    return instance

@app.post("/task-instances/{instance_id}/complete")
def complete_task(instance_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    instance = db.query(TaskInstance).filter(TaskInstance.id == instance_id).first()
    if not instance:
        return {"message": "Task not found"}
    if not can_act_for_staff(user, instance.staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    template = db.query(TaskTemplate).filter(TaskTemplate.id == instance.template_id).first()
    if template and template.photo_required == "yes":
        photo_count = db.query(TaskPhoto).filter(TaskPhoto.instance_id == instance_id).count()
        if photo_count < (template.photo_count or 1):
            return {"message": f"Photo proof required ({photo_count}/{template.photo_count or 1} uploaded)"}
    if instance.task_type in ("checklist", "substeps"):
        pending = db.query(TaskSubitem).filter(
            TaskSubitem.instance_id == instance_id, TaskSubitem.status != "DONE"
        ).count()
        if pending:
            return {"message": f"{pending} items still pending"}
    instance.status = "DONE"
    instance.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(instance)
    return instance

@app.post("/task-instances/{instance_id}/cant-do")
def cant_do_task(instance_id: int, data: CantDoInput, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    instance = db.query(TaskInstance).filter(TaskInstance.id == instance_id).first()
    if not instance:
        return {"message": "Task not found"}
    if not can_act_for_staff(user, instance.staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    instance.status = "CANT_DO"
    instance.cant_do_reason = data.reason
    instance.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(instance)
    send_notification(
        recipient="management",
        message=f"CAN'T DO: {instance.title} on {instance.date} - reason: {data.reason}"
    )
    return instance


# ---- Photos (camera capture only; server stamps the time) ----
@app.post("/photos")
async def upload_photo(
    staff_id: int,
    file: UploadFile = File(...),
    instance_id: int | None = None,
    subitem_id: int | None = None,
    kind: str = "task",
    db: Session = Depends(get_db),
    user: AppUser = Depends(require_user)
):
    if not can_act_for_staff(user, staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    ext = os.path.splitext(file.filename or "")[1] or ".jpg"
    filename = f"{uuid.uuid4().hex}{ext}"
    with open(os.path.join(UPLOAD_DIR, filename), "wb") as f:
        f.write(await file.read())
    photo = TaskPhoto(
        staff_id=staff_id, instance_id=instance_id, subitem_id=subitem_id,
        kind=kind, file_path=f"uploads/task_photos/{filename}"
    )
    db.add(photo)
    if subitem_id is not None:
        subitem = db.query(TaskSubitem).filter(TaskSubitem.id == subitem_id).first()
        if subitem:
            subitem.status = "DONE"
            subitem.completed_at = datetime.utcnow()
    db.commit()
    db.refresh(photo)
    return photo


# ---- Selfie punch-in (staff attendance) ----
@app.post("/staff/{staff_id}/punch-in")
async def punch_in(staff_id: int, file: UploadFile = File(...), db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    if not can_act_for_staff(user, staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    ext = os.path.splitext(file.filename or "")[1] or ".jpg"
    filename = f"punch_{uuid.uuid4().hex}{ext}"
    with open(os.path.join(UPLOAD_DIR, filename), "wb") as f:
        f.write(await file.read())
    photo = TaskPhoto(staff_id=staff_id, kind="punch_in", file_path=f"uploads/task_photos/{filename}")
    db.add(photo)
    db.flush()
    record = StaffAttendance(staff_id=staff_id, date=date.today().isoformat(), photo_id=photo.id)
    db.add(record)
    db.commit()
    db.refresh(record)
    return record

@app.get("/staff/{staff_id}/punch-in")
def get_punch_in(staff_id: int, date: str, db: Session = Depends(get_db), user: AppUser = Depends(require_user)):
    if not can_act_for_staff(user, staff_id, db):
        raise HTTPException(status_code=403, detail="Forbidden")
    record = db.query(StaffAttendance).filter(
        StaffAttendance.staff_id == staff_id, StaffAttendance.date == date
    ).first()
    return record or {"message": "Not punched in"}


# ================= PHASE 2: ESCALATION + MANAGEMENT =================
class ReassignInput(BaseModel):
    staff_id: int

class EscalationSettingsInput(BaseModel):
    warden_enabled: str = "no"  # yes | no
    reminder_minutes: int | None = None
    escalate_mgmt_minutes: int | None = None
    escalate_admin_minutes: int | None = None

class TaskTemplateUpdate(BaseModel):
    title: str | None = None
    icon: str | None = None
    staff_ids: str | None = None
    task_type: str | None = None
    subitem_labels: list[str] | None = None
    schedule_time: str | None = None
    deadline_time: str | None = None
    recurrence_type: str | None = None
    recurrence_days: str | None = None
    photo_required: str | None = None
    photo_count: int | None = None
    reminder_minutes: int | None = None
    escalate_mgmt_minutes: int | None = None
    escalate_admin_minutes: int | None = None
    urgent: str | None = None


@app.post("/escalations/check")
def manual_escalation_check(db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    """Run the escalation checker on demand (scheduler also runs it every 30s)."""
    fired = check_escalations(db)
    return {"message": f"Escalation check complete, {fired} notification(s) sent"}


@app.get("/escalations")
def list_escalations(property_id: int | None = None, date: str | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    query = db.query(EscalationLog).join(TaskInstance, EscalationLog.instance_id == TaskInstance.id)
    if property_id is not None:
        query = query.filter(TaskInstance.property_id == property_id)
    if date is not None:
        query = query.filter(TaskInstance.date == date)
    logs = query.order_by(EscalationLog.created_at.desc()).all()
    return [
        {
            "id": log.id, "instance_id": log.instance_id, "level": log.level,
            "recipient": log.recipient, "message": log.message,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in logs
    ]


@app.get("/buildings/{property_id}/escalation-settings")
def get_escalation_settings(property_id: int, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    return get_building_settings(db, property_id)


@app.put("/buildings/{property_id}/escalation-settings")
def update_escalation_settings(property_id: int, data: EscalationSettingsInput, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    settings = get_building_settings(db, property_id)
    settings.warden_enabled = "yes" if data.warden_enabled == "yes" else "no"
    settings.reminder_minutes = data.reminder_minutes
    settings.escalate_mgmt_minutes = data.escalate_mgmt_minutes
    settings.escalate_admin_minutes = data.escalate_admin_minutes
    db.commit()
    db.refresh(settings)
    return settings


@app.get("/task-instances")
def list_task_instances(date: str, property_id: int | None = None, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    query = db.query(TaskInstance).filter(TaskInstance.date == date)
    if property_id is not None:
        query = query.filter(TaskInstance.property_id == property_id)
    instances = query.order_by(TaskInstance.schedule_time).all()
    result = []
    for inst in instances:
        row = instance_to_dict(inst, db)
        staff = db.query(Staff).filter(Staff.id == inst.staff_id).first()
        row["staff_name"] = staff.name if staff else f"#{inst.staff_id}"
        row["staff_phone"] = staff.phone if staff else None
        result.append(row)
    return result


@app.post("/task-instances/{instance_id}/reassign")
def reassign_task(instance_id: int, data: ReassignInput, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    instance = db.query(TaskInstance).filter(TaskInstance.id == instance_id).first()
    if not instance:
        return {"message": "Task not found"}
    new_staff = db.query(Staff).filter(Staff.id == data.staff_id).first()
    if not new_staff:
        return {"message": "Staff not found"}
    old_staff = db.query(Staff).filter(Staff.id == instance.staff_id).first()
    old_name = old_staff.name if old_staff else f"#{instance.staff_id}"
    instance.staff_id = new_staff.id
    db.commit()
    db.refresh(instance)
    send_notification(
        recipient=f"staff:{new_staff.id}",
        message=f"Task reassigned to you: {instance.title} on {instance.date} (was {old_name})"
    )
    return instance


@app.patch("/task-templates/{template_id}")
def update_task_template(template_id: int, update: TaskTemplateUpdate, scope: str = "future", db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    """scope=future edits the template (all future occurrences); scope=today edits only today's pending instances."""
    template = db.query(TaskTemplate).filter(TaskTemplate.id == template_id).first()
    if not template:
        return {"message": "Template not found"}
    data = {k: v for k, v in update.dict().items() if v is not None}
    if scope == "today":
        instances = db.query(TaskInstance).filter(
            TaskInstance.template_id == template_id,
            TaskInstance.date == date.today().isoformat(),
            TaskInstance.status.in_(["PENDING", "IN_PROGRESS"])
        ).all()
        for inst in instances:
            for field in ("title", "icon", "schedule_time", "deadline_time"):
                if field in data:
                    setattr(inst, field, data[field])
        db.commit()
        return {"message": f"Updated {len(instances)} instance(s) for today only"}
    if "subitem_labels" in data:
        data["subitem_labels"] = json.dumps(data["subitem_labels"])
    for key, value in data.items():
        setattr(template, key, value)
    db.commit()
    db.refresh(template)
    return template


@app.get("/management/overview")
def management_overview(property_id: int, date: str, db: Session = Depends(get_db), user: AppUser = Depends(require_modules("exceptions", "admin"))):
    """Exceptions-only view: overdue tasks, can't-do reports, absent staff + daily summary."""
    instances = db.query(TaskInstance).filter(
        TaskInstance.property_id == property_id, TaskInstance.date == date
    ).all()
    now = datetime.now()
    overdue, cant_do = [], []
    done = late = 0
    for inst in instances:
        deadline = datetime.fromisoformat(f"{inst.date}T{inst.deadline_time}:00")
        staff = db.query(Staff).filter(Staff.id == inst.staff_id).first()
        staff_name = staff.name if staff else f"#{inst.staff_id}"
        staff_phone = staff.phone if staff else None
        if inst.status == "DONE":
            done += 1
            if inst.completed_at and inst.completed_at > deadline:
                late += 1
        elif inst.status == "CANT_DO":
            cant_do.append({
                "id": inst.id, "title": inst.title, "icon": inst.icon,
                "staff_id": inst.staff_id, "staff_name": staff_name, "staff_phone": staff_phone,
                "reason": inst.cant_do_reason, "time": inst.schedule_time,
            })
        elif now > deadline:
            overdue.append({
                "id": inst.id, "title": inst.title, "icon": inst.icon,
                "staff_id": inst.staff_id, "staff_name": staff_name, "staff_phone": staff_phone,
                "status": inst.status, "deadline": inst.deadline_time,
                "minutes_overdue": int((now - deadline).total_seconds() / 60),
            })
    # absent staff: has tasks today but no punch-in
    staff_ids_today = {inst.staff_id for inst in instances}
    absent = []
    for sid in staff_ids_today:
        punched = db.query(StaffAttendance).filter(
            StaffAttendance.staff_id == sid, StaffAttendance.date == date
        ).first()
        if not punched:
            staff = db.query(Staff).filter(Staff.id == sid).first()
            if staff and staff.active == "active":
                absent.append({"id": staff.id, "name": staff.name, "phone": staff.phone, "duties": staff.duties})
    unresolved = len(overdue) + len(cant_do)
    return {
        "summary": {"done": done, "late": late, "unresolved": unresolved, "total": len(instances)},
        "overdue": overdue, "cant_do": cant_do, "absent": absent,
    }


def row_to_dict(row):
    if row is None:
        return None
    return {c.name: (v.isoformat() if isinstance(v, datetime) else v) for c in row.__table__.columns for v in [getattr(row, c.name)]}


def me_payload(user: AppUser, db: Session) -> dict:
    org = db.query(Organization).filter(Organization.id == user.organization_id).first() if user.organization_id else None
    prop = db.query(Property).filter(Property.id == user.property_id).first() if user.property_id else None
    return {
        "user": {"id": user.id, "username": user.username, "name": user.name,
                 "roles": sorted(user_roles(user, db))},
        "modules": compute_modules(user, db),
        "student": row_to_dict(db.query(Student).filter(Student.id == user.student_id).first()) if user.student_id else None,
        "technician": row_to_dict(db.query(Technician).filter(Technician.id == user.technician_id).first()) if user.technician_id else None,
        "warden": row_to_dict(db.query(Warden).filter(Warden.id == user.warden_id).first()) if user.warden_id else None,
        "staff": row_to_dict(db.query(Staff).filter(Staff.id == user.staff_id).first()) if user.staff_id else None,
        "organization": {"id": org.id, "name": org.name} if org else None,
        "property": {"id": prop.id, "name": prop.name} if prop else None,
    }


class LoginInput(BaseModel):
    username: str
    pin: str


@app.post("/auth/login")
def login(data: LoginInput, response: Response, db: Session = Depends(get_db)):
    user = db.query(AppUser).filter(AppUser.username == data.username.strip().lower()).first()
    if not user or user.pin_hash != hash_pin(data.pin) or user.active != "active":
        raise HTTPException(status_code=401, detail="Wrong username or PIN")
    token = secrets.token_hex(24)
    db.add(AuthSession(token=token, user_id=user.id,
                       expires_at=datetime.utcnow() + timedelta(hours=SESSION_TTL_HOURS)))
    db.commit()
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                        max_age=SESSION_TTL_HOURS * 3600)
    return me_payload(user, db)


@app.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.query(AuthSession).filter(AuthSession.token == token).delete()
        db.commit()
    response.delete_cookie(SESSION_COOKIE)
    return {"message": "Logged out"}


@app.get("/auth/me")
def auth_me(user: AppUser = Depends(require_user), db: Session = Depends(get_db)):
    return me_payload(user, db)


# ---- Phase 8: forgot PIN + reset PIN ----

class ForgotPinInput(BaseModel):
    username: str
    phone: str


def _registered_phone(user: AppUser, db: Session) -> str | None:
    """The phone the office has on record for this login (staff/tech/warden/allotment)."""
    if user.staff_id:
        s = db.query(Staff).filter(Staff.id == user.staff_id).first()
        return s.phone if s else None
    if user.technician_id:
        t = db.query(Technician).filter(Technician.id == user.technician_id).first()
        return t.phone if t else None
    if user.warden_id:
        w = db.query(Warden).filter(Warden.id == user.warden_id).first()
        return w.phone if w else None
    if user.allotment_id:
        a = db.query(Allotment).filter(Allotment.id == user.allotment_id).first()
        if a:
            if a.student_phone:
                return a.student_phone
            form = json.loads(a.form_data) if a.form_data else {}
            return form.get("student_mobile")
    return None


@app.post("/auth/forgot-pin")
def forgot_pin(data: ForgotPinInput, db: Session = Depends(get_db)):
    """Public: username + registered phone -> PIN-reset request notification to
    admin AND management. Always answers the same way (no user enumeration)."""
    user = db.query(AppUser).filter(AppUser.username == data.username.strip().lower()).first()
    registered = _registered_phone(user, db) if user and user.active == "active" else None
    digits = lambda p: "".join(ch for ch in (p or "") if ch.isdigit())
    if registered and digits(registered) == digits(data.phone):
        msg = (f"PIN reset requested for '{user.username}' ({user.name}). "
               f"Verify their identity, then reset their PIN and share the new one offline.")
        send_notification("admin", msg)
        send_notification("management", msg)
    return {"message": "If the details match our records, the office has been notified."}


class ResetPinInput(BaseModel):
    username: str


@app.post("/users/reset-pin")
def reset_pin(data: ResetPinInput, db: Session = Depends(get_db),
              user: AppUser = Depends(require_modules("admin", "exceptions"))):
    """Admin/management resets any person's PIN; the new temp PIN is shown once."""
    target = db.query(AppUser).filter(AppUser.username == data.username.strip().lower()).first()
    if not target:
        raise HTTPException(status_code=404, detail="No login with that username")
    pin = generate_pin()
    target.pin_hash = hash_pin(pin)
    db.commit()
    return {"username": target.username, "pin": pin}


# ---- page routes: the unified app serves every module view ----
# page routes must always revalidate — a stale cached page can carry outdated
# auth logic (a cached index.html once caused a 401 reload loop)
NO_CACHE = {"Cache-Control": "no-cache, must-revalidate"}


@app.get("/")
def page_landing():
    return FileResponse("landing.html", headers=NO_CACHE)


@app.get("/login")
def page_login(request: Request, db: Session = Depends(get_db)):
    if get_session_user(request, db):
        return RedirectResponse("/home")
    return FileResponse("login.html", headers=NO_CACHE)


@app.get("/forgot-pin")
def page_forgot_pin():
    return FileResponse("forgot-pin.html", headers=NO_CACHE)


@app.get("/home")
def page_home(request: Request, db: Session = Depends(get_db)):
    if not get_session_user(request, db):
        return RedirectResponse("/login")
    return FileResponse("home.html", headers=NO_CACHE)


@app.get("/app/dashboard")
def page_dashboard(request: Request, db: Session = Depends(get_db)):
    if not get_session_user(request, db):
        return RedirectResponse("/login")
    return FileResponse("dashboard.html", headers=NO_CACHE)


@app.get("/app/staff")
def page_staff(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login")
    if "my-tasks" not in compute_modules(user, db):
        return PlainTextResponse("403 — you don't have access to this module", status_code=403)
    return FileResponse("staff.html", headers=NO_CACHE)


@app.get("/app/management")
def page_management(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login")
    if "exceptions" not in compute_modules(user, db):
        return PlainTextResponse("403 — you don't have access to this module", status_code=403)
    return FileResponse("management.html", headers=NO_CACHE)


@app.get("/app/admission")
def page_admission(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login")
    if not {"admission", "my-documents"} & set(compute_modules(user, db)):
        return PlainTextResponse("403 — you don't have access to this module", status_code=403)
    return FileResponse("admission.html", headers=NO_CACHE)


# ================= PHASE 4: ADMIN TABS + REPORTS =================
class StaffUpdate(BaseModel):
    name: str | None = None
    phone: str | None = None
    duties: str | None = None
    property_id: int | None = None
    active: str | None = None

class FlagInput(BaseModel):
    flag: str  # "flagged" | "ok"


@app.patch("/staff/{staff_id}")
def update_staff(staff_id: int, update: StaffUpdate, db: Session = Depends(get_db),
                 user: AppUser = Depends(require_modules("admin"))):
    staff = db.query(Staff).filter(Staff.id == staff_id).first()
    if not staff:
        return {"message": "Staff not found"}
    for key, value in {k: v for k, v in update.dict().items() if v is not None}.items():
        setattr(staff, key, value)
    db.commit()
    db.refresh(staff)
    if update.active is not None:
        sync_login_active(db, "staff_id", staff.id, update.active)
    return staff


@app.get("/photos")
def list_photos(date: str, property_id: int | None = None, db: Session = Depends(get_db),
                user: AppUser = Depends(require_modules("exceptions", "admin"))):
    """Proof wall: photos taken on a date (server timestamp), newest first."""
    photos = db.query(TaskPhoto).all()
    rows = []
    for p in photos:
        if not p.taken_at or p.taken_at.date().isoformat() != date:
            continue
        staff = db.query(Staff).filter(Staff.id == p.staff_id).first()
        inst = db.query(TaskInstance).filter(TaskInstance.id == p.instance_id).first() if p.instance_id else None
        if property_id is not None:
            pid = inst.property_id if inst else (staff.property_id if staff else None)
            if pid != property_id:
                continue
        rows.append({
            "id": p.id, "kind": p.kind, "file_path": p.file_path,
            "taken_at": p.taken_at.isoformat(), "flag": p.flag or "ok",
            "staff_id": p.staff_id, "staff_name": staff.name if staff else f"#{p.staff_id}",
            "task_title": inst.title if inst else ("Punch-in" if p.kind == "punch_in" else None),
        })
    rows.sort(key=lambda r: r["taken_at"], reverse=True)
    return rows


@app.patch("/photos/{photo_id}/flag")
def flag_photo(photo_id: int, data: FlagInput, db: Session = Depends(get_db),
               user: AppUser = Depends(require_modules("exceptions", "admin"))):
    photo = db.query(TaskPhoto).filter(TaskPhoto.id == photo_id).first()
    if not photo:
        return {"message": "Photo not found"}
    photo.flag = "flagged" if data.flag == "flagged" else "ok"
    db.commit()
    db.refresh(photo)
    if photo.flag == "flagged":
        staff = db.query(Staff).filter(Staff.id == photo.staff_id).first()
        send_notification(
            recipient="management",
            message=f"Photo #{photo.id} flagged as fake by {user.name} (staff: {staff.name if staff else photo.staff_id})"
        )
    return photo


@app.get("/staff-attendance")
def staff_attendance(property_id: int, date: str, db: Session = Depends(get_db),
                     user: AppUser = Depends(require_modules("exceptions", "admin"))):
    records = db.query(StaffAttendance).filter(StaffAttendance.date == date).all()
    rows = []
    for r in records:
        staff = db.query(Staff).filter(Staff.id == r.staff_id).first()
        if not staff or staff.property_id != property_id:
            continue
        photo = db.query(TaskPhoto).filter(TaskPhoto.id == r.photo_id).first() if r.photo_id else None
        rows.append({
            "staff_id": r.staff_id, "staff_name": staff.name, "duties": staff.duties,
            "punched_in_at": r.punched_in_at.isoformat() if r.punched_in_at else None,
            "photo_path": photo.file_path if photo else None,
        })
    rows.sort(key=lambda r: r["punched_in_at"] or "")
    return rows


@app.get("/reports/staff-performance")
def staff_performance(property_id: int, from_date: str, to_date: str, format: str = "json",
                      db: Session = Depends(get_db),
                      user: AppUser = Depends(require_modules("exceptions", "admin"))):
    """On-time % per person over a date range (inclusive). Missed = not done by end of day."""
    instances = db.query(TaskInstance).filter(
        TaskInstance.property_id == property_id,
        TaskInstance.date >= from_date, TaskInstance.date <= to_date
    ).all()
    per_staff = {}
    for inst in instances:
        staff = db.query(Staff).filter(Staff.id == inst.staff_id).first()
        name = staff.name if staff else f"#{inst.staff_id}"
        row = per_staff.setdefault(inst.staff_id, {
            "staff_id": inst.staff_id, "staff_name": name,
            "assigned": 0, "done": 0, "on_time": 0, "late": 0, "missed": 0,
        })
        row["assigned"] += 1
        deadline = datetime.fromisoformat(f"{inst.date}T{inst.deadline_time}:00")
        if inst.status == "DONE":
            row["done"] += 1
            if inst.completed_at and inst.completed_at <= deadline:
                row["on_time"] += 1
            else:
                row["late"] += 1
        else:
            row["missed"] += 1  # PENDING / IN_PROGRESS past the day / CANT_DO
    report = []
    for row in per_staff.values():
        denom = row["done"] or 0
        row["on_time_pct"] = round(100 * row["on_time"] / denom) if denom else 0
        report.append(row)
    report.sort(key=lambda r: r["staff_name"])

    if format == "csv":
        lines = ["staff_id,staff_name,assigned,done,on_time,late,missed,on_time_pct"]
        for r in report:
            lines.append(",".join(str(r[k]) for k in
                         ["staff_id", "staff_name", "assigned", "done", "on_time", "late", "missed", "on_time_pct"]))
        return Response(
            content="\n".join(lines) + "\n",
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="staff-performance_{from_date}_{to_date}.csv"'},
        )
    return report


# ================= PHASE 7: ADMIN OVERSIGHT VIEWS =================
# The admin is not a resident — these are org-wide oversight tables, each
# filtered server-side by building (property_id) AND status together.

MAINTENANCE_STATUS_MAP = {
    "pending": ["NEW", "PENDING_ACCEPTANCE"],
    "accepted": ["ASSIGNED"],
    "in_progress": ["REOPENED"],
    "resolved": ["RESOLVED", "CLOSED"],
    "escalated": ["UNASSIGNED_ESCALATE"],
    # "rejected" is handled separately: tickets at least one technician rejected
}


def admin_org_properties(user: AppUser, db: Session):
    return db.query(Property).filter(Property.organization_id == user.organization_id).all()


@app.get("/app/oversight")
def page_oversight(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/")
    allowed = compute_modules(user, db)
    if not any(k in allowed for k in ("ov-attendance", "ov-maintenance", "ov-fees",
                                      "ov-housekeeping", "ov-vacancy")):
        return PlainTextResponse("403 — you don't have access to this module", status_code=403)
    return FileResponse("oversight.html", headers=NO_CACHE)


@app.get("/admin/overview/attendance")
def overview_attendance(date: str | None = None, property_id: int | None = None,
                        status: str = "all", db: Session = Depends(get_db),
                        user: AppUser = Depends(require_modules("ov-attendance"))):
    """Rows: student, room, building, status, time — for a date (default today)."""
    target = date or datetime.now().date().isoformat()
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    prop_names = {p.id: p.name for p in props}
    students = db.query(Student).filter(Student.property_id.in_(prop_names.keys())).all()
    records = {r.student_id: r for r in db.query(AttendanceRecord).filter(
        AttendanceRecord.student_id.in_([s.id for s in students]),
        AttendanceRecord.date == target
    ).all()} if students else {}
    status = status.lower()
    rows = []
    for s in students:
        rec = records.get(s.id)
        row_status = rec.status if rec else "NOT_MARKED"
        if status == "present" and row_status != "PRESENT":
            continue
        if status == "absent" and row_status != "ABSENT":
            continue
        if status == "late" and row_status != "LATE":
            continue
        rows.append({
            "student_id": s.id, "student": s.name, "room": s.room_number,
            "building": prop_names.get(s.property_id), "status": row_status,
            "time": rec.arrival_time if rec else None,
        })
    rows.sort(key=lambda r: (r["building"] or "", r["room"], r["student"]))
    return rows


@app.get("/admin/overview/maintenance")
def overview_maintenance(property_id: int | None = None, status: str = "all",
                         db: Session = Depends(get_db),
                         user: AppUser = Depends(require_modules("ov-maintenance"))):
    """Rows: ticket, room, building, category, technician, age."""
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    prop_names = {p.id: p.name for p in props}
    tickets = db.query(Ticket).filter(Ticket.property_id.in_(prop_names.keys()))
    status = status.lower()
    if status in MAINTENANCE_STATUS_MAP:
        tickets = tickets.filter(Ticket.status.in_(MAINTENANCE_STATUS_MAP[status]))
    elif status == "rejected":
        tickets = tickets.filter(Ticket.rejected_technician_ids != "")
    tickets = tickets.order_by(Ticket.created_at.desc()).all()
    technicians = {t.id: t.name for t in db.query(Technician).filter(
        Technician.organization_id == user.organization_id).all()}
    now = datetime.utcnow()
    rows = []
    for t in tickets:
        age_days = (now - t.created_at).days if t.created_at else 0
        rows.append({
            "ticket_id": t.id, "room": t.room_number,
            "building": prop_names.get(t.property_id),
            "category": t.category, "description": t.description,
            "technician": technicians.get(t.technician_id, "—"),
            "status": t.status, "age_days": age_days,
        })
    return rows


@app.get("/admin/overview/fees")
def overview_fees(property_id: int | None = None, status: str = "all",
                  db: Session = Depends(get_db),
                  user: AppUser = Depends(require_modules("ov-fees"))):
    """Rows: student, building, room/bed, amount, due date. OVERDUE = unpaid past due date."""
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    prop_names = {p.id: p.name for p in props}
    records = db.query(FeeRecord).filter(FeeRecord.property_id.in_(prop_names.keys())).all()
    students = {s.id: s for s in db.query(Student).filter(
        Student.property_id.in_(prop_names.keys())).all()}
    today = datetime.now().date().isoformat()
    status = status.lower()
    rows = []
    for r in records:
        if r.status == "VOID":
            continue  # cancelled-allotment fee records are voided, never shown
        derived = "PAID" if r.status == "PAID" else ("OVERDUE" if r.due_date < today else "PENDING")
        if status != "all" and derived.lower() != status:
            continue
        student = students.get(r.student_id)
        rows.append({
            "fee_id": r.id, "student": student.name if student else f"#{r.student_id}",
            "building": prop_names.get(r.property_id),
            "room": student.room_number if student else "—",
            "label": r.label, "amount": r.amount, "due_date": r.due_date,
            "status": derived, "paid_date": r.paid_date,
        })
    rows.sort(key=lambda r: (r["building"] or "", r["due_date"]))
    return rows


@app.get("/admin/overview/housekeeping")
def overview_housekeeping(date: str | None = None, property_id: int | None = None,
                          status: str = "all", db: Session = Depends(get_db),
                          user: AppUser = Depends(require_modules("ov-housekeeping"))):
    """Today's task instances. Rows: staff, task, building, status, photo link."""
    target = date or datetime.now().date().isoformat()
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    prop_names = {p.id: p.name for p in props}
    instances = db.query(TaskInstance).filter(
        TaskInstance.property_id.in_(prop_names.keys()),
        TaskInstance.date == target
    ).order_by(TaskInstance.schedule_time).all()
    now = datetime.now()
    status = status.lower()
    rows = []
    for inst in instances:
        if inst.status == "DONE":
            derived = "DONE"
        elif inst.status == "CANT_DO":
            derived = "CANT_DO"
        else:
            deadline = datetime.fromisoformat(f"{inst.date}T{inst.deadline_time}:00")
            derived = "OVERDUE" if now > deadline else "PENDING"
        if status != "all" and derived.lower() != status.replace(" ", "_"):
            continue
        staff = db.query(Staff).filter(Staff.id == inst.staff_id).first()
        photo = db.query(TaskPhoto).filter(TaskPhoto.instance_id == inst.id).first()
        rows.append({
            "instance_id": inst.id, "staff": staff.name if staff else f"#{inst.staff_id}",
            "task": f"{inst.icon} {inst.title}", "building": prop_names.get(inst.property_id),
            "schedule_time": inst.schedule_time, "deadline": inst.deadline_time,
            "status": derived, "cant_do_reason": inst.cant_do_reason,
            "photo": photo.file_path if photo else None,
        })
    return rows


@app.get("/admin/overview/vacancy")
def overview_vacancy(property_id: int | None = None, db: Session = Depends(get_db),
                     user: AppUser = Depends(require_modules("ov-vacancy"))):
    """Per building: total/occupied/empty beds + drill-down to which room/bed is empty."""
    props = admin_org_properties(user, db)
    if property_id is not None:
        props = [p for p in props if p.id == property_id]
    result = []
    for p in props:
        rooms = db.query(Room).filter(Room.property_id == p.id).order_by(Room.room_number).all()
        total = occupied = empty = 0
        room_rows = []
        for room in rooms:
            beds = db.query(Bed).filter(Bed.room_id == room.id).order_by(Bed.label).all()
            bed_rows = []
            for b in beds:
                occupant = db.query(Student).filter(Student.id == b.student_id).first() if b.student_id else None
                bed_rows.append({
                    "bed": b.label, "status": b.status,
                    "occupant": occupant.name if occupant else None,
                })
            occ = sum(1 for b in bed_rows if b["status"] == "OCCUPIED")
            avail = sum(1 for b in bed_rows if b["status"] == "AVAILABLE")
            total += room.capacity
            occupied += occ
            empty += avail
            room_rows.append({
                "room_id": room.id, "room": room.room_number, "floor": room.floor,
                "room_type": room.room_type, "capacity": room.capacity,
                "occupied": occ, "empty": avail, "beds": bed_rows,
            })
        result.append({
            "property_id": p.id, "building": p.name,
            "total_beds": total, "occupied": occupied, "empty": empty,
            "rooms": room_rows,
        })
    return result
