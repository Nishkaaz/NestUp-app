import requests

API_URL = "http://127.0.0.1:8080"

def view_all():
    technicians = requests.get(f"{API_URL}/technicians").json()
    tech_lookup = {t["id"]: t["name"] for t in technicians}

    print("=" * 70)
    print("TECHNICIANS")
    print("=" * 70)
    for t in technicians:
        print(f"  ID {t['id']:<3} | {t['name']:<10} | {t['expertise']:<12} | {t['phone']}")

    tickets = requests.get(f"{API_URL}/tickets").json()

    print()
    print("=" * 70)
    print("TICKETS")
    print("=" * 70)
    for t in tickets:
        tech_name = tech_lookup.get(t["technician_id"], "— none —")
        print(f"  ID {t['id']:<3} | Room {t['room_number']:<5} | {t['category']:<10} | "
              f"{t['priority']:<6} | STATUS: {t['status']:<20} | Tech: {tech_name}")
        print(f"        Desc: {t['description']}")
        print()

if __name__ == "__main__":
    view_all()