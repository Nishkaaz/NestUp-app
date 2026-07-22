"""Seed demo rooms + fee records for the Phase 7 admin oversight views.

Run once:  venv/Scripts/python seed_rooms_fees.py

Idempotent — skips rooms/fee records that already exist.

Assumptions (until Phase 6A/6B land real inventory and billing):
- Rooms are seeded per building with capacities >= current occupants, derived
  from the room numbers students already occupy, plus some empty rooms so the
  vacancy drill-down has visible empty beds.
- Fee records are simple per-student rows ("Rent - July 2026"); Phase 6B
  replaces this with allotment-driven installment records.
"""
from database import SessionLocal, engine
from models import Base, Room, FeeRecord, Property, Student

Base.metadata.create_all(bind=engine)

# property_id -> [(room_number, floor, room_type, capacity)]
ROOMS = {
    1: [("15", "1", "non-AC 3-sharing", 3), ("16", "1", "AC 2-sharing", 2),
        ("17", "2", "non-AC 4-sharing", 4)],
    2: [("5", "1", "non-AC 2-sharing", 2), ("6", "1", "AC 3-sharing", 3)],
    3: [("1", "1", "non-AC 4-sharing", 4), ("4", "1", "AC 2-sharing", 2),
        ("2", "1", "non-AC 2-sharing", 2)],
    4: [("1", "1", "non-AC 3-sharing", 3), ("2", "1", "AC 2-sharing", 2)],
}

# student name -> (status, due_date, paid_date)
FEES = {
    "Nishka": ("PAID", "2026-07-10", "2026-07-03"),
    "niyati": ("PENDING", "2026-07-10", None),   # overdue
    "riya": ("PAID", "2026-07-10", "2026-07-08"),
    "shreya": ("PENDING", "2026-07-31", None),   # pending, not yet due
    "hania": ("PENDING", "2026-07-05", None),    # overdue
    "ruru": ("PAID", "2026-07-10", "2026-07-09"),
    "kuhu": ("PENDING", "2026-07-15", None),     # overdue
}

db = SessionLocal()

for prop_id, rooms in ROOMS.items():
    prop = db.query(Property).filter(Property.id == prop_id).first()
    if not prop:
        print(f"SKIP property #{prop_id}: not found")
        continue
    for room_number, floor, room_type, capacity in rooms:
        exists = db.query(Room).filter(
            Room.property_id == prop_id, Room.room_number == room_number).first()
        if exists:
            print(f"room {room_number} @ {prop.name}: already exists")
            continue
        db.add(Room(property_id=prop_id, room_number=room_number, floor=floor,
                    room_type=room_type, capacity=capacity))
        print(f"room {room_number} @ {prop.name}: created (cap {capacity})")

for student in db.query(Student).all():
    spec = FEES.get(student.name)
    if not spec:
        continue
    status, due_date, paid_date = spec
    exists = db.query(FeeRecord).filter(
        FeeRecord.student_id == student.id, FeeRecord.label == "Rent - July 2026").first()
    if exists:
        print(f"fee for {student.name}: already exists")
        continue
    db.add(FeeRecord(organization_id=1, property_id=student.property_id,
                     student_id=student.id, label="Rent - July 2026",
                     amount=12000, due_date=due_date, status=status,
                     paid_date=paid_date))
    print(f"fee for {student.name}: {status} due {due_date}")

db.commit()
db.close()
print("done")
