"""Seed demo users for the unified login (Phase 3).

Run once:  venv/Scripts/python seed_users.py

Demo credentials (PIN for everyone is 1234, except admin = 0000):
  admin     / 0000  - Head Office (everything)
  sunita    / 1234  - staff: chef + warden (Building A) -> my-tasks + roll call
  rekha     / 1234  - staff: housekeeping + laundry (Building A) -> my-tasks
  meena     / 1234  - staff: housekeeping + laundry (Building B) -> my-tasks
  ramesh    / 1234  - staff + technician -> ticket inbox + task cards
  vikram    / 1234  - management -> exceptions dashboard
  nishka    / 1234  - student -> my complaints, my attendance
  meena.w   / 1234  - warden (wardens table) -> roll call, late arrivals, records
"""
from database import SessionLocal, engine
from models import Base, AppUser, Staff, Student, Technician, Warden
from main import hash_pin

Base.metadata.create_all(bind=engine)

# username, pin, display name, roles, link column, link id
USERS = [
    ("admin",   "0000", "Head Office",    "admin",            None,          None),
    ("sunita",  "1234", "Sunita",         "staff",            "staff_id",    1),
    ("rekha",   "1234", "Rekha",          "staff",            "staff_id",    2),
    ("meena",   "1234", "Meena",          "staff",            "staff_id",    3),
    ("ramesh",  "1234", "Ramesh",         "staff,technician", "staff_id",    4),
    ("vikram",  "1234", "Vikram",         "management",       "staff_id",    5),
    ("nishka",  "1234", "Nishka",         "student",          "student_id",  1),
    ("meena.w", "1234", "Meena (Warden)", "warden",           "warden_id",   1),
]

db = SessionLocal()
for username, pin, name, roles, link_col, link_id in USERS:
    org_id = prop_id = None
    technician_id = None
    if link_col == "staff_id":
        staff = db.query(Staff).filter(Staff.id == link_id).first()
        if not staff:
            print(f"SKIP {username}: staff #{link_id} not found — run seed_staff.py first")
            continue
        org_id, prop_id = staff.organization_id, staff.property_id
        if "technician" in roles:
            tech = db.query(Technician).filter(Technician.name == name).first()
            technician_id = tech.id if tech else None
    elif link_col == "student_id":
        student = db.query(Student).filter(Student.id == link_id).first()
        if not student:
            print(f"SKIP {username}: student #{link_id} not found")
            continue
        prop_id = student.property_id
        org_id = 1
    elif link_col == "warden_id":
        warden = db.query(Warden).filter(Warden.id == link_id).first()
        if not warden:
            print(f"SKIP {username}: warden #{link_id} not found")
            continue
        prop_id = warden.property_id
        org_id = 1
    else:  # admin
        org_id = 1

    user = db.query(AppUser).filter(AppUser.username == username).first()
    if user:
        user.pin_hash = hash_pin(pin)
        user.name = name
        user.roles = roles
        user.staff_id = link_id if link_col == "staff_id" else user.staff_id
        user.student_id = link_id if link_col == "student_id" else user.student_id
        user.warden_id = link_id if link_col == "warden_id" else user.warden_id
        user.technician_id = technician_id or user.technician_id
        user.organization_id = org_id
        user.property_id = prop_id
        user.active = "active"
        print(f"updated {username}")
    else:
        db.add(AppUser(
            username=username, pin_hash=hash_pin(pin), name=name, roles=roles,
            staff_id=link_id if link_col == "staff_id" else None,
            student_id=link_id if link_col == "student_id" else None,
            warden_id=link_id if link_col == "warden_id" else None,
            technician_id=technician_id,
            organization_id=org_id, property_id=prop_id,
        ))
        print(f"created {username}")
db.commit()
db.close()
print("done")
