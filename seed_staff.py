"""Seed demo data for the Staff Duty module into hostel.db (org "kalash", id=1).
Idempotent: safe to re-run. Run with: venv/Scripts/python.exe seed_staff.py
"""
import json
from database import SessionLocal
from models import Property, Staff, TaskTemplate

ORG_ID = 1
MON_SAT = "0,1,2,3,4,5"  # Python weekday: Mon=0 .. Sat=5

db = SessionLocal()


def get_or_create_property(name):
    prop = db.query(Property).filter(Property.organization_id == ORG_ID, Property.name == name).first()
    if not prop:
        prop = Property(organization_id=ORG_ID, name=name)
        db.add(prop)
        db.commit()
        db.refresh(prop)
        print(f"  created property: {name} (id={prop.id})")
    return prop


def get_or_create_staff(name, property_id, duties, phone=None):
    person = db.query(Staff).filter(Staff.name == name, Staff.property_id == property_id).first()
    if not person:
        person = Staff(organization_id=ORG_ID, property_id=property_id, name=name, duties=duties, phone=phone)
        db.add(person)
        db.commit()
        db.refresh(person)
        print(f"  created staff: {name} [{duties}] (id={person.id})")
    return person


def get_or_create_template(title, **kwargs):
    tpl = db.query(TaskTemplate).filter(TaskTemplate.title == title).first()
    if not tpl:
        tpl = TaskTemplate(title=title, organization_id=ORG_ID, **kwargs)
        db.add(tpl)
        db.commit()
        db.refresh(tpl)
        print(f"  created template: {title} (id={tpl.id})")
    return tpl


print("Seeding staff duty module demo data...")

building_a = db.query(Property).filter(Property.organization_id == ORG_ID).first()
print(f"Building A = existing property id={building_a.id} ({building_a.name})")
building_b = get_or_create_property("Kalash PG - Building B")

sunita = get_or_create_staff("Sunita", building_a.id, "chef,warden", phone="9820000001")
rekha = get_or_create_staff("Rekha", building_a.id, "housekeeping,laundry", phone="9820000002")
meena = get_or_create_staff("Meena", building_b.id, "housekeeping,laundry", phone="9820000003")
ramesh = get_or_create_staff("Ramesh", building_a.id, "technician", phone="9876543210")
vikram = get_or_create_staff("Vikram", building_a.id, "management", phone="9820000004")

rooms = [f"Room {i}" for i in range(1, 9)]

get_or_create_template(
    "Breakfast", icon="🍳", property_id=building_a.id, staff_ids=str(sunita.id),
    task_type="simple", schedule_time="08:00", deadline_time="08:30",
    recurrence_type="weekly", recurrence_days=MON_SAT,
)
get_or_create_template(
    "Lunch", icon="🍛", property_id=building_a.id, staff_ids=str(sunita.id),
    task_type="simple", schedule_time="13:00", deadline_time="13:30",
    recurrence_type="weekly", recurrence_days=MON_SAT,
)
get_or_create_template(
    "Clean Building A Floor 2", icon="🧹", property_id=building_a.id, staff_ids=str(rekha.id),
    task_type="checklist", subitem_labels=json.dumps(rooms),
    schedule_time="10:00", deadline_time="12:00",
    recurrence_type="weekly", recurrence_days=MON_SAT,
)
get_or_create_template(
    "Laundry", icon="🧺", property_id=building_a.id, staff_ids=f"{rekha.id},{meena.id}",
    task_type="substeps", subitem_labels=json.dumps(["Collected", "Washed", "Dried", "Returned"]),
    schedule_time="16:00", deadline_time="18:00",
    recurrence_type="weekly", recurrence_days=MON_SAT,
)
get_or_create_template(
    "Water leak response", icon="🚰", property_id=building_a.id, staff_ids=str(ramesh.id),
    task_type="simple", schedule_time="09:00", deadline_time="09:30",
    recurrence_type="weekly", recurrence_days=MON_SAT, urgent="yes",
)
# Warden-duty task for Sunita so her feed demonstrates the merged multi-duty timeline
get_or_create_template(
    "Night roll call", icon="📋", property_id=building_a.id, staff_ids=str(sunita.id),
    task_type="simple", photo_required="no", schedule_time="23:00", deadline_time="23:30",
    recurrence_type="weekly", recurrence_days=MON_SAT,
)

db.close()
print("Done.")
