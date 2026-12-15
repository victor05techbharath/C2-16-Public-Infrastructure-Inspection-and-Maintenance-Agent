"""Creates demo teams, accounts and sample assets. Safe to run twice."""
import sys
from datetime import timedelta

from werkzeug.security import generate_password_hash

from ward import db, service
from ward.app import create_app

TEAMS = [("Electrical crew", "Electrical", 3), ("Civil crew", "Civil", 3), ("Pump mechanics", "Mechanical", 2),
         ("Sanitation team", "Sanitation", 2), ("Fire-safety officer", "Fire safety", 2)]
USERS = [("citizen", "citizen123", "Demo citizen", "public", None), ("officer", "officer123", "Ward officer", "employee", None),
         ("admin", "admin123", "Administrator", "admin", None),
         ("superadmin", "super1234", "Super Admin", "super_admin", None),
         ("electric", "tech12345", "Electrician", "technician", "Electrical crew"),
         ("civil", "tech12345", "Civil technician", "technician", "Civil crew"), ("pump", "tech12345", "Pump mechanic", "technician", "Pump mechanics"),
         ("sanitation", "tech12345", "Sanitation worker", "technician", "Sanitation team"),
         ("fire", "tech12345", "Fire-safety officer", "technician", "Fire-safety officer")]
# id, type, name, place, x, y, age years, criticality, exposed, condition, days since inspection, failures, complaints (days, text, severity)
ASSETS = [
    ("SL-014", "Streetlight", "Streetlight, pole 14", "School Road, near primary school", 190, 120, 8, 4, 1, 2, 70, [160, 95, 21],
     [(22, "Light is off at night", 8), (20, "Dark stretch outside school", 6), (6, "स्कूल के पास की लाइट फिर बंद है", 7)]),
    ("WP-002", "Water pump", "Booster pump 2", "Sector 3 pumping station", 640, 90, 10, 5, 0, 3, 62, [140, 48], [(9, "Low water pressure", 4)]),
    ("DR-007", "Drain", "Storm drain 7", "Market junction, low-lying", 400, 235, 18, 4, 1, 2, 95, [130], [(40, "Water logging after rain", 9), (12, "Bad smell, blocked", 7)]),
    ("FX-021", "Fire extinguisher", "Extinguisher 21", "Community hall", 250, 330, 6, 5, 0, 4, 44, [], []),
    ("PT-003", "Public toilet", "Toilet block 3", "Bus stand", 490, 200, 9, 4, 0, 3, 11, [75], [(3, "No water supply", 6)]),
    ("RD-011", "Road segment", "Hospital Road, 300 m", "Approach to district hospital", 600, 300, 6, 5, 1, 3, 50, [], [(15, "Potholes near gate", 7)]),
    ("CC-005", "CCTV camera", "Camera 5", "Railway underpass", 330, 420, 5, 3, 1, 4, 80, [110], []),
    ("PK-004", "Park equipment", "Swing set 4", "Children's park", 120, 260, 7, 3, 1, 3, 33, [], [(25, "Chain looks rusted", 5)]),
    ("SL-022", "Streetlight", "Streetlight, pole 22", "Residential lane 6", 100, 400, 2, 2, 0, 5, 30, [], []),
    ("DR-012", "Drain", "Drain 12", "Residential lane 2", 700, 410, 7, 2, 0, 4, 25, [], []),
]


def seed(con):
    if con.execute("SELECT COUNT(*) FROM assets").fetchone()[0]:
        # Ensure superadmin demo user exists on pre-seeded databases too
        if not con.execute("SELECT 1 FROM users WHERE username='superadmin'").fetchone():
            con.execute("INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
                        ("superadmin", "Super Admin", generate_password_hash("super1234"), "super_admin", None))
        return False
    for t in TEAMS:
        con.execute("INSERT INTO teams VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET skill=excluded.skill, capacity=excluded.capacity", t)
    for username, password, name, role, team in USERS:
        con.execute("INSERT OR IGNORE INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
                    (username, name, generate_password_hash(password), role, team))
    citizen = con.execute("SELECT id FROM users WHERE username='citizen'").fetchone()[0]
    ago = lambda days: service.today() - timedelta(days=days)
    for i, kind, name, place, x, y, age, crit, exposed, cond, inspected, failures, complaints in ASSETS:
        con.execute("INSERT INTO assets(id,type,name,place,map_x,map_y,installed_on,criticality,exposed,condition,last_inspected) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (i, kind, name, place, x, y, ago(int(age * 365.25)).isoformat(), crit, exposed, cond, ago(inspected).isoformat()))
        for d in failures:
            service.event(con, i, "failure", "Failure recorded", on=ago(d))
            service.event(con, i, "maintenance", "Patch repair completed", on=ago(d - 1))
        for d, text, sev in complaints:
            con.execute("INSERT INTO complaints(asset_id,user_id,text,created_on,severity) VALUES(?,?,?,?,?)",
                        (i, citizen, text, ago(d).isoformat(), sev))
            service.event(con, i, "complaint", f"Citizen complaint: {text}", "Demo citizen", on=ago(d))
        service.event(con, i, "inspection", f"Condition {cond} of 5", "Ward officer", on=ago(inspected))
    return True


if __name__ == "__main__":
    app = create_app()
    con = db.connect(app.config["DB"])
    print("Sample data created." if seed(con) else "Data already exists. Delete the data folder to start again.")
    con.commit()
    sys.exit(0)
