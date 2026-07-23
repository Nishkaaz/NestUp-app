from sqlalchemy import Column, Integer, String, DateTime
from sqlalchemy.orm import declarative_base
from datetime import datetime

Base = declarative_base()


class Organization(Base):
    __tablename__ = "organizations"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)


class Property(Base):
    __tablename__ = "properties"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)


class Student(Base):
    __tablename__ = "students"
    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)
    room_number = Column(String, nullable=False)
    active = Column(String, default="active")


class Technician(Base):
    __tablename__ = "technicians"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)
    expertise = Column(String, nullable=False)
    phone = Column(String, nullable=True)
    active = Column(String, default="active")


class Warden(Base):
    __tablename__ = "wardens"
    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)
    phone = Column(String, nullable=True)
    active = Column(String, default="active")


class Ticket(Base):
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, nullable=False)
    room_number = Column(String, nullable=False)
    category = Column(String, nullable=True)
    priority = Column(String, default="MEDIUM")
    description = Column(String, nullable=True)
    status = Column(String, default="NEW")
    technician_id = Column(Integer, nullable=True)
    rejected_technician_ids = Column(String, default="")
    proposed_visit_time = Column(String, nullable=True)
    visit_time_status = Column(String, nullable=True)
    visit_time_reject_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True, index=True)
    recipient = Column(String, nullable=False)
    message = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    is_read = Column(String, default="unread")


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(Integer, nullable=False)
    date = Column(String, nullable=False)
    status = Column(String, default="ABSENT")
    arrival_time = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ================= STAFF DUTY MODULE =================

class Staff(Base):
    __tablename__ = "staff"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    property_id = Column(Integer, nullable=False)
    name = Column(String, nullable=False)
    phone = Column(String, nullable=True)
    duties = Column(String, default="")  # comma-separated: chef,housekeeping,laundry,warden,technician,management
    active = Column(String, default="active")
    created_at = Column(DateTime, default=datetime.utcnow)


class TaskTemplate(Base):
    __tablename__ = "task_templates"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    property_id = Column(Integer, nullable=False)
    title = Column(String, nullable=False)
    icon = Column(String, default="🧹")
    staff_ids = Column(String, nullable=False)  # comma-separated staff ids (one instance per person per day)
    task_type = Column(String, default="simple")  # simple | checklist | substeps
    subitem_labels = Column(String, default="[]")  # JSON list of room names (checklist) or step names (substeps)
    schedule_time = Column(String, nullable=False)  # "08:00" - task appears
    deadline_time = Column(String, nullable=False)  # "08:30" - task due
    recurrence_type = Column(String, default="daily")  # daily | weekly | custom
    recurrence_days = Column(String, default="")  # weekly: "0,1,2,3,4,5" (Mon=0); custom: "2026-07-20,2026-07-22"
    photo_required = Column(String, default="yes")
    photo_count = Column(Integer, default=1)
    reminder_minutes = Column(Integer, default=15)
    escalate_mgmt_minutes = Column(Integer, default=30)
    escalate_admin_minutes = Column(Integer, default=120)
    urgent = Column(String, default="no")
    active = Column(String, default="active")
    created_at = Column(DateTime, default=datetime.utcnow)


class TaskInstance(Base):
    __tablename__ = "task_instances"
    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, nullable=False)
    staff_id = Column(Integer, nullable=False)
    property_id = Column(Integer, nullable=False)
    date = Column(String, nullable=False)
    title = Column(String, nullable=False)
    icon = Column(String, default="🧹")
    task_type = Column(String, default="simple")
    schedule_time = Column(String, nullable=False)
    deadline_time = Column(String, nullable=False)
    status = Column(String, default="PENDING")  # PENDING | IN_PROGRESS | DONE | CANT_DO
    cant_do_reason = Column(String, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class TaskSubitem(Base):
    __tablename__ = "task_subitems"
    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, nullable=False)
    label = Column(String, nullable=False)
    status = Column(String, default="PENDING")  # PENDING | DONE
    completed_at = Column(DateTime, nullable=True)


class TaskPhoto(Base):
    __tablename__ = "task_photos"
    id = Column(Integer, primary_key=True, index=True)
    staff_id = Column(Integer, nullable=False)
    instance_id = Column(Integer, nullable=True)
    subitem_id = Column(Integer, nullable=True)
    kind = Column(String, default="task")  # task | subitem | punch_in | cant_do
    file_path = Column(String, nullable=False)
    taken_at = Column(DateTime, default=datetime.utcnow)  # server-side timestamp
    flag = Column(String, default="ok")  # ok | flagged  (flag-as-fake review by management/admin)


class StaffAttendance(Base):
    __tablename__ = "staff_attendance"
    id = Column(Integer, primary_key=True, index=True)
    staff_id = Column(Integer, nullable=False)
    date = Column(String, nullable=False)
    punched_in_at = Column(DateTime, default=datetime.utcnow)
    photo_id = Column(Integer, nullable=True)


class BuildingSettings(Base):
    __tablename__ = "building_settings"
    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, nullable=False, unique=True)
    warden_enabled = Column(String, default="no")  # warden tier in escalation ladder: yes | no (default no)
    reminder_minutes = Column(Integer, nullable=True)  # NULL = fall back to template value
    escalate_mgmt_minutes = Column(Integer, nullable=True)
    escalate_admin_minutes = Column(Integer, nullable=True)


class EscalationLog(Base):
    __tablename__ = "escalation_log"
    id = Column(Integer, primary_key=True, index=True)
    instance_id = Column(Integer, nullable=False)
    level = Column(String, nullable=False)  # staff_reminder | warden | management | admin
    recipient = Column(String, nullable=False)
    message = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


# ================= PHASE 6A-pre / 7: ROOMS & BEDS =================

class Room(Base):
    __tablename__ = "rooms"
    id = Column(Integer, primary_key=True, index=True)
    property_id = Column(Integer, nullable=False)
    room_number = Column(String, nullable=False)
    floor = Column(String, default="1")
    room_type = Column(String, default="non-AC")  # e.g. "AC 2-sharing", "non-AC"
    capacity = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)


class Bed(Base):
    __tablename__ = "beds"
    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, nullable=False, index=True)
    label = Column(String, nullable=False)  # "A", "B", "C"...
    # lifecycle: AVAILABLE -> RESERVED -> BOOKED -> OCCUPIED -> CLEANING -> AVAILABLE, plus BLOCKED
    status = Column(String, default="AVAILABLE")  # AVAILABLE | RESERVED | BOOKED | OCCUPIED | CLEANING | BLOCKED
    student_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class FeeRecord(Base):
    __tablename__ = "fee_records"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    property_id = Column(Integer, nullable=False)
    student_id = Column(Integer, nullable=False)
    label = Column(String, nullable=False)  # e.g. "Rent - July 2026"
    amount = Column(Integer, nullable=False)  # in rupees
    due_date = Column(String, nullable=False)  # ISO date
    status = Column(String, default="PENDING")  # PENDING | PAID | VOID (OVERDUE is derived: PENDING past due_date)
    paid_date = Column(String, nullable=True)
    allotment_id = Column(Integer, nullable=True)  # set when auto-created from an approved allotment
    installment_no = Column(Integer, nullable=True)  # 1-based installment number within the allotment
    escalation_level = Column(String, default="")  # "" -> reminded -> management -> admin (fee ladder)
    created_at = Column(DateTime, default=datetime.utcnow)


# ================= PHASE 3: UNIFIED LOGIN =================

class AppUser(Base):
    __tablename__ = "app_users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, nullable=False, unique=True)
    pin_hash = Column(String, nullable=False)
    name = Column(String, nullable=False)
    roles = Column(String, default="")  # comma-separated: student,staff,technician,warden,management,admin,applicant,intern
    student_id = Column(Integer, nullable=True)
    technician_id = Column(Integer, nullable=True)
    warden_id = Column(Integer, nullable=True)
    staff_id = Column(Integer, nullable=True)
    allotment_id = Column(Integer, nullable=True)  # staged applicant login -> allotments.id
    property_id = Column(Integer, nullable=True)
    organization_id = Column(Integer, nullable=True)
    active = Column(String, default="active")
    created_at = Column(DateTime, default=datetime.utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token = Column(String, primary_key=True)
    user_id = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)


# ================= PHASE 6A: ALLOTMENTS, ADMISSIONS & DOCUMENTS =================

class Allotment(Base):
    __tablename__ = "allotments"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    property_id = Column(Integer, nullable=False)
    room_id = Column(Integer, nullable=False)
    bed_id = Column(Integer, nullable=False)
    student_name = Column(String, nullable=False)
    student_phone = Column(String, nullable=True)
    negotiated_total = Column(Integer, nullable=False)  # in rupees, per-student negotiated price
    booking_amount = Column(Integer, nullable=False)  # in rupees
    start_date = Column(String, nullable=False)  # ISO date
    end_date = Column(String, nullable=False)  # ISO date
    installments = Column(String, default="[]")  # JSON list [{"amount": N, "due_date": "YYYY-MM-DD"}]
    ad_sl_no = Column(Integer, nullable=False)  # sequential serial per org
    admission_no = Column(String, nullable=False, unique=True)  # e.g. "ADM-1-0007"
    ground_staff_id = Column(Integer, nullable=True)  # staff.id handling the admission
    status = Column(String, default="RESERVED")  # RESERVED | FORM_SUBMITTED | SENT_BACK | APPROVED | CANCELLED
    form_data = Column(String, nullable=True)  # JSON of the student-filled admission form
    correction_note = Column(String, nullable=True)
    created_by = Column(Integer, nullable=False)  # app_users.id of whoever created the allotment
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_by = Column(Integer, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    payment_verified_by = Column(Integer, nullable=True)
    payment_verified_at = Column(DateTime, nullable=True)
    app_user_id = Column(Integer, nullable=True)  # staged applicant login
    student_id = Column(Integer, nullable=True)  # set on approval


class AllotmentAudit(Base):
    __tablename__ = "allotment_audit"
    id = Column(Integer, primary_key=True, index=True)
    allotment_id = Column(Integer, nullable=False, index=True)
    action = Column(String, nullable=False)  # created | submitted | approved | sent_back | cancelled | payment_verified
    actor_id = Column(Integer, nullable=True)
    actor_name = Column(String, nullable=True)
    note = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Document(Base):
    __tablename__ = "documents"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    owner_user_id = Column(Integer, nullable=False)  # app_users.id of the uploader
    allotment_id = Column(Integer, nullable=True)
    student_id = Column(Integer, nullable=True)
    category = Column(String, nullable=False)
    file_path = Column(String, nullable=False)
    original_name = Column(String, nullable=True)
    status = Column(String, default="PENDING")  # PENDING | VERIFIED | REJECTED
    review_note = Column(String, nullable=True)
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class DocumentCategory(Base):
    __tablename__ = "document_categories"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    label = Column(String, nullable=False)


# ================= PHASE 6B: FEES & RECEIPTS =================

class PaymentProof(Base):
    __tablename__ = "payment_proofs"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    fee_record_id = Column(Integer, nullable=False)
    student_id = Column(Integer, nullable=False)
    utr = Column(String, nullable=False)  # UTR / transaction ID typed by the student
    screenshot_path = Column(String, nullable=False)
    status = Column(String, default="PENDING")  # PENDING | VERIFIED | REJECTED
    review_note = Column(String, nullable=True)
    reviewed_by = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Receipt(Base):
    __tablename__ = "receipts"
    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(Integer, nullable=False)
    receipt_no = Column(Integer, nullable=False)  # sequential per org; displayed as R-{org}-{no:05d}
    fee_record_id = Column(Integer, nullable=True)  # set for installment payments
    allotment_id = Column(Integer, nullable=True)  # set for booking-amount receipts
    student_id = Column(Integer, nullable=True)  # NULL only for pre-approval booking receipts
    label = Column(String, nullable=False)  # what was paid for
    amount = Column(Integer, nullable=False)  # in rupees
    payment_mode = Column(String, nullable=False)  # one of PAYMENT_MODES
    payment_date = Column(String, nullable=False)  # ISO date
    channel = Column(String, nullable=False)  # OFFICE | ONLINE | BOOKING
    received_by = Column(String, nullable=False)  # name of whoever received/verified
    pdf_path = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)