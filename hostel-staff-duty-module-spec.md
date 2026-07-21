# Hostel Staff Duty & Punctuality Module — Build Spec

## 0. EXISTING PROJECT — EXTEND, DO NOT REBUILD

A working system already exists in this folder. **Extend it. Do NOT scaffold a new app, do NOT change the stack, do NOT break existing endpoints or logins.**

Already built and working:
- **FastAPI backend** (`main.py`, run with `uvicorn main:app --reload --port 8080`)
- **SQLite database** (`hostel.db`) with real data: org "kalash", property/building 1, students, technicians, wardens
- **`dashboard.html`** with four portals: Student (complaints + attendance), Technician (ticket inbox with accept/reject/propose-time/resolve + notifications), Warden (roll call, late arrivals, records), Admin (tickets, buildings, technicians, wardens, students, notifications)
- Existing modules: complaints/tickets, attendance/roll-call, late arrivals with management notification, notifications inbox

This spec adds the **next module: staff task management** (timed duties with photo proof + escalation). It must reuse the existing org/building/user structure and the existing notifications mechanism, and match the existing portal style (server-rendered/vanilla HTML like dashboard.html, no new frontend framework).

---

## 1. Overview

Build a task verification system for hostel staff (housekeeping, laundry, chef, technician). Every duty is a **timed task with photo proof**. Missed deadlines automatically escalate: **Staff → Management → Admin**. Staff have low literacy, so the staff side must be icon-driven, large-button, minimal-text, with a Hindi/English language toggle.

---

## 2. Tech Stack (use what exists)

- **FastAPI + SQLite (`hostel.db`)** — extend existing backend and DB via migrations/new tables
- **APScheduler** (or equivalent) inside the FastAPI app for the recurring-task generator and escalation timers
- **New portal pages in the same style as dashboard.html** (e.g., `staff.html`, `management.html`) — no React/Next.js, no new build tooling
- **Camera capture via `getUserMedia`** in the browser — real camera only, NO file-upload/gallery picker
- Photo files stored on disk under `uploads/task_photos/` with server-side timestamp recorded in DB
- Notifications: reuse the existing notifications inbox/table

---

## 3. Core Concept: Person-Based Duties (NOT separate role logins)

- A **person** can hold **multiple duties** (e.g., the chef may also be the warden; housekeeping staff also do laundry).
- Model: a `staff` table (or extend existing users) with a **duties** list per person, linked to org + building.
- Each person sees ONE merged **"Today's Work"** feed — a chronological timeline of all their tasks for the day, regardless of duty type. No role switching, no re-login.
- If an existing warden also has chef duties, her warden portal shows her task cards inline in the same feed — one login, one timeline.
- Simple login consistent with existing portals (name/phone + org pick is fine, match what Technician login already does).

---

## 4. Recurring Task Engine (MOST IMPORTANT FEATURE)

Management creates **task templates**, never daily tasks manually. A template has:

- Title + icon/emoji (e.g., "Breakfast 🍳", "Clean Block A Floor 2")
- Assigned person(s), building/block/floor/rooms (reuse existing building structure)
- Schedule time + deadline (e.g., appears 8:00 AM, due 8:30 AM)
- **Recurrence: Daily / Weekly (pick days, e.g., Mon–Sat) / Custom dates**
- Photo proof: required yes/no, number of photos
- Optional **checklist sub-items** (e.g., 8 rooms, each ticked individually with its own photo)
- Optional **sub-step flow** (e.g., laundry: Collected → Washed → Dried → Returned, each step a tick + photo)
- Escalation timers per template (defaults: staff reminder +15 min, escalate to management +30 min, escalate to admin +2 hrs)
- **Urgent flag** — urgent tasks notify management AND admin in parallel, skipping the queue

Engine behavior:

- APScheduler job auto-generates task **instances** from active templates (daily at midnight, and on server start for today if missing).
- Editing a template asks: **"this occurrence only" vs "all future occurrences"**.
- Pausing a template stops future generation but keeps history.
- Management can **reassign any instance** to another person with one tap (for absences).

New tables (indicative): `staff`, `task_templates`, `task_instances`, `task_subitems`, `task_photos`, `escalation_log`. Reuse existing `notifications` if suitable.

---

## 5. Staff Portal — "Today's Work" Feed (`staff.html`)

- Header: staff name/photo, **selfie punch-in** (staff attendance).
- Chronological task cards: time, icon, status color — 🔴 pending/overdue, 🟡 in progress, 🟢 done.
- Tapping a task card opens the **camera directly** (getUserMedia — no gallery/file picker, so old photos can't be reused). Server records timestamp + building on save.
- **Checklist tasks** (cleaning 8 rooms): grid of room tiles; tap room → camera → tile turns green. Partial completion visible live.
- **Meal tasks**: single photo at scheduled time.
- **Laundry task**: one collective card with sub-step ticks (Collected → Washed → Dried → Returned).
- **No typing anywhere.** "Can't Do" uses preset reason chips (e.g., "No water", "Need material", "Room locked") + photo.
- Task statuses: Pending → In Progress → Done / Can't Do.
- English/Hindi toggle on every screen; icons + photos over text.
- Mobile-first: max 4–6 elements per screen, large touch targets, high contrast.

---

## 6. Escalation & Notifications

- Ladder: **Staff → Management → Admin**.
- **Warden tier exists in the model but is an ON/OFF switch per building (default OFF).** When OFF, escalations skip warden entirely and go straight to management.
- Flow: deadline missed → staff reminder at grace period → management alerted (building, task, person, minutes overdue) → if management doesn't act within their window, admin alerted with full context ("pending 4.5 hrs, assigned to Sunita, Block A").
- Escalation timers configurable per building and per task category.
- Every escalation written to `escalation_log` (auditable) AND pushed via the existing notifications inbox.
- Reuse the existing late-arrival → management notification pattern for consistency.

---

## 7. Dashboards

### Management (`management.html` — new portal)
- **"Exceptions only"** view: overdue tasks, can't-do reports, absent staff — across all buildings, with building filter.
- One-tap reassign; tap-to-call staff member.
- **Task template manager**: create / edit / pause recurring templates.
- Daily summary card: "Today: 42 done, 5 late, 2 unresolved."
- Live floor-map: room tiles turning green as cleaning progresses.

### Admin (extend existing Admin portal in dashboard.html)
- New tabs: **Staff**, **Task Templates**, **Escalation Settings**, **Proof Wall** (gallery of today's timestamped task photos), **Staff Performance** (on-time % per person, export CSV/Excel).
- Full CRUD: staff, duties, templates, per-building escalation settings (incl. warden on/off toggle).
- Assign multiple duties to one person.
- Override any task status, reassign anything, deactivate users.
- Keep all existing Admin tabs working untouched.

---

## 8. Demo Seed Data (add to existing hostel.db, org "kalash")

- **Buildings**: reuse existing property 1 as Building A; add Building B.
- **Staff**:
  - Sunita — duties: Chef + Warden (Building A) — tests the merged feed
  - Rekha — duties: Housekeeping + Laundry (Building A)
  - Meena — duties: Housekeeping + Laundry (Building B)
  - (Ramesh the technician already exists — give him task templates too)
- **Users**: Vikram — Management
- **Templates** (all recurring Mon–Sat):
  - Breakfast photo, 8:00 AM, due 8:30 AM (Sunita)
  - Lunch photo, 1:00 PM, due 1:30 PM (Sunita)
  - Clean Building A Floor 2 — 8-room checklist, 10:00 AM, due 12:00 PM (Rekha)
  - Laundry — sub-step flow, 4:00 PM (Rekha + Meena)
  - One URGENT template: "Water leak response" (Ramesh)

---

## 9. Build Phases — COMPLETE IN ORDER, ONE AT A TIME

### Phase 1 — Engine + Staff Portal
New tables, person-based multi-duty model, recurring task engine with APScheduler, `staff.html` Today's Work feed, getUserMedia camera capture, checklist + sub-step + meal task types, selfie punch-in.
**Acceptance checks:**
- [ ] Templates auto-generate instances for today on server start
- [ ] Sunita sees breakfast + warden-related tasks in ONE feed
- [ ] Cleaning checklist tiles turn green per room with photo
- [ ] Photos saved with server timestamps; no file-upload path exists
- [ ] All existing portals/endpoints still work unchanged

### Phase 2 — Escalation + Management Portal
Escalation timers, per-building warden on/off switch (default OFF), urgent parallel alerts, `management.html` exceptions view, reassign, template manager, live floor-map, daily summary.
**Acceptance checks:**
- [ ] Manually set a task's deadline in the past → reminder → management alert → admin alert fires in sequence (visible in notifications inbox + escalation_log)
- [ ] Warden switch OFF means warden receives zero alerts
- [ ] Urgent template alerts management + admin simultaneously

### Phase 3 — Unified Login & Role-Based UI
Replace the scattered portal files and name-picker dropdowns with ONE app: a single login page where every person (student, staff, warden, management, admin) logs in with a username + PIN/password. Server-side sessions. After login, the person lands on a home dashboard showing ONLY their modules:
- Student → my complaints, my attendance
- Chef → meal task cards
- Housekeeping → checklist tasks
- Technician → ticket inbox + task cards
- Warden → roll call, late arrivals + her own task cards if she also has staff duties
- Management → exceptions dashboard
- Admin → everything
A person with multiple duties (chef + warden) sees all her modules merged on one home screen. The server enforces access — a student session cannot fetch staff tasks even by guessing URLs. Keep the existing portal pages as the module views, but route to them through the unified login and hide modules the person doesn't have. Remove all name-picker dropdown logins.
**Acceptance checks:**
- [ ] One login page works for all demo users; each sees only their own modules
- [ ] Opening a staff URL while logged in as a student is refused server-side
- [ ] Sunita (chef + warden) sees meal tasks AND roll call on one home screen
- [ ] Name-picker dropdowns are gone from every page

### Phase 4 — Admin Tabs + Reports
Staff CRUD, template CRUD from UI, escalation settings UI, proof wall (gallery of timestamped task photos with a "flag as fake" button for management/admin), attendance records, performance report with CSV/Excel export, Hindi toggle polish.
**Acceptance checks:**
- [ ] Admin can create a building, staff person, and template end-to-end from UI
- [ ] Proof wall shows today's photos with timestamps and flagging works
- [ ] On-time % report exports correctly

### Phase 5 (OPTIONAL) — AI Photo Content Check
After each photo upload, asynchronously call a vision AI API with a task-type-specific question: "Does this photo show a freshly prepared meal?" / "Does this photo show a clean, tidy room?". Verdicts: PASS or SUSPICIOUS. SUSPICIOUS photos are FLAGGED for human review on the Proof Wall — never auto-rejected, because lighting/angles cause false positives. The human makes the final call.

MULTI-TENANT REQUIREMENT (this is a paid add-on per customer): the AI check is enabled PER ORGANIZATION, not globally. Add an `ai_photo_check_enabled` boolean (and API key config) on the org. Admin toggles it per org from the Admin portal. Orgs with it off behave exactly as before — no AI calls, no cost. This lets the product be sold as: human proof wall included, AI verification as an optional add-on per hostel. Uploads must work normally for orgs with the flag off.
**Acceptance checks:**
- [ ] Uploading an unrelated photo (e.g., a blank wall) to a breakfast task gets flagged SUSPICIOUS
- [ ] A real meal photo passes
- [ ] Flagged photos appear highlighted on the Proof Wall
- [ ] Per-org toggle works: org A (flag ON) gets AI checks, org B (flag OFF) uploads photos with zero AI calls
- [ ] With no API key configured, everything still works, just without AI checks

---

## 10. Working Agreement

- Build ONE phase at a time; after each phase, start the server with `uvicorn main:app --reload --port 8080` and verify every acceptance check against the real `hostel.db` before starting the next phase.
- `git init` if not already a repo; commit after each phase.
- Do NOT modify or break existing endpoints, portals, or tables — add alongside them.
- Do not add heavy dependencies; APScheduler + existing stack should suffice.
- If a requirement is ambiguous, choose the simpler option and note the assumption in the commit message.
