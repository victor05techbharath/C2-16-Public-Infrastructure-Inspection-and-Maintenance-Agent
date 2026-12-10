import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, useData } from "./api";
import { AssistantPanel, Field, Form, Icon, Toast, useAction, values } from "./common";
import { CitizenDashboard, Complaints, Profile, Report } from "./public";
import { Assets, Jobs, MapView, OfficerDashboard, Schedule, Verify } from "./staff";
import { AdminAnalytics, AgentLog, Orders, Settings, Users } from "./admin";

const NAV = {
  public: [
    ["dashboard", "Dashboard", "dashboard"],
    ["track", "My Complaints", "complaints"],
    ["report", "Report Issue", "report"],
    ["profile", "Profile", "profile"],
  ],
  employee: [
    ["dashboard", "Dashboard", "dashboard"],
    ["track", "Complaints", "complaints"],
    ["assets", "Assets", "assets"],
    ["map", "Risk Map", "map"],
    ["verify", "Verify Work", "orders"],
    ["schedule", "Reports", "analytics"],
    ["report", "Log Complaint", "report"],
  ],
  technician: [
    ["jobs", "Work Orders", "orders"],
    ["map", "Assets Map", "map"],
    ["profile", "Profile", "profile"],
  ],
  admin: [
    ["dashboard", "Dashboard", "dashboard"],
    ["users", "Users", "users"],
    ["assets", "Assets", "assets"],
    ["orders", "Work Orders", "orders"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule", "clock"],
    ["map", "Risk Map", "map"],
    ["agent", "AI Agent", "ai"],
    ["settings", "Settings", "settings"],
  ],
};

const ROLE_PRESETS = [
  { key: "public", label: "Citizen", demoUser: "citizen", icon: "profile" },
  { key: "employee", label: "Employee", demoUser: "officer", icon: "orders" },
  { key: "admin", label: "Admin", demoUser: "admin", icon: "shield" },
  { key: "technician", label: "Technician", demoUser: "electric", icon: "settings" },
];

function Brand({ badge }) {
  return (
    <div className="brand">
      <div className="brand-mark"><Icon name="logo" size={20} /></div>
      <div>
        <div className="brand-name-row">
          <span className="brand-name">WardSense</span>
          {badge && <span className="brand-badge">{badge}</span>}
        </div>
        <div className="brand-tag">Smart Ward. Safer City.</div>
      </div>
    </div>
  );
}

function Login({ signedIn }) {
  const [register, setRegister] = useState(false);
  const [roleChoice, setRoleChoice] = useState("public");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [infoTab, setInfoTab] = useState("home");
  const [busy, run] = useAction();

  const pickRole = (r) => {
    setRoleChoice(r.key);
    setRegister(false);
    setUsername(r.demoUser);
    setPassword("");
  };

  return (
    <div className="landing-wrap">
      <div className="landing-bg" />
      <div className="landing-grid-overlay" aria-hidden="true" />

      <header className="landing-header">
        <Brand badge="C2-16" />
        <nav className="landing-nav" aria-label="Landing navigation">
          {[["home", "Home"], ["about", "About"], ["services", "Services"], ["contact", "Contact"]].map(([k, label]) => (
            <button key={k} type="button" className={infoTab === k ? "active" : ""} onClick={() => setInfoTab(k)}>{label}</button>
          ))}
        </nav>
      </header>

      <main className="landing-main">
        <div className="hero-column">
          <div className="hero-eyebrow">
            <span className="eyebrow-dot" aria-hidden="true" />
            <span>Municipal Infrastructure Intelligence</span>
          </div>

          <h1 className="hero-title">
            Risk-Based Inspection and Maintenance for <span className="hero-accent">Public Infrastructure</span>
          </h1>
          <p className="hero-sub">Monitor · Assess · Maintain · Serve</p>

          {infoTab === "home" && (
            <>
              <div className="hero-metrics" aria-label="Platform capabilities">
                <div className="metric-chip"><b>8 Asset Classes</b><span>3 PoC Deep Flows</span></div>
                <div className="metric-chip"><b>0–100 Risk Engine</b><span>Deterministic Rules</span></div>
                <div className="metric-chip"><b>HITL Verified</b><span>Auditable Closures</span></div>
              </div>
              <div className="hero-features">
                <div className="feature-tile">
                  <div className="feature-icon"><Icon name="report" size={20} /></div>
                  <b>Report Issues</b>
                  <span className="muted">Geo-tagged citizen complaints with photos</span>
                </div>
                <div className="feature-tile">
                  <div className="feature-icon cyan"><Icon name="trend" size={20} /></div>
                  <b>Track Progress</b>
                  <span className="muted">Real-time work orders &amp; field verification</span>
                </div>
                <div className="feature-tile">
                  <div className="feature-icon"><Icon name="shield" size={20} /></div>
                  <b>Ensure Safety</b>
                  <span className="muted">Rule-enforced AI risk scoring &amp; dispatch</span>
                </div>
              </div>
            </>
          )}
          {infoTab === "about" && (
            <div className="panel info-panel">
              <h2>About WardSense</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                WardSense prioritizes municipal assets using a transparent 100-point risk model, recurring-failure detection,
                Google Maps ward visualization, and Gemini-assisted triage.
              </p>
            </div>
          )}
          {infoTab === "services" && (
            <div className="panel info-panel">
              <h2>Monitored Infrastructure</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                Streetlights, Water Pumps, Storm Drains, Road Segments, Public Toilets, CCTV Cameras, Park Equipment, and Fire Extinguishers.
              </p>
            </div>
          )}
          {infoTab === "contact" && (
            <div className="panel info-panel">
              <h2>Demo Access</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                Select any role on the right to pre-fill its demo username: Citizen (`citizen` / `citizen123`),
                Officer (`officer` / `officer123`), Admin (`admin` / `admin123`), or Technician (`electric` / `tech12345`).
              </p>
            </div>
          )}
        </div>

        <section className="login-card" aria-label="Sign in panel">
          <div className="login-card-head">
            <div>
              <h2>{register ? "Create Citizen Account" : "Sign in to WardSense"}</h2>
              <p className="muted">{register ? "Register to report and track ward issues." : "Select a workspace role or enter credentials"}</p>
            </div>
            <div className="mode-toggle" role="tablist" aria-label="Authentication mode">
              <button type="button" role="tab" aria-selected={!register} className={!register ? "active" : ""} onClick={() => setRegister(false)}>Sign In</button>
              <button type="button" role="tab" aria-selected={register} className={register ? "active" : ""} onClick={() => setRegister(true)}>Register</button>
            </div>
          </div>

          {!register && (
            <div className="role-list role-grid">
              {ROLE_PRESETS.map((r) => (
                <button
                  type="button"
                  key={r.key}
                  className={`role-option ${roleChoice === r.key ? "selected" : ""}`}
                  onClick={() => pickRole(r)}
                >
                  <span className="role-icon"><Icon name={r.icon} size={16} /></span>
                  <span className="role-meta">
                    <span className="role-label">{r.label}</span>
                    <small>{r.demoUser}</small>
                  </span>
                </button>
              ))}
            </div>
          )}

          <Form
            className="stack login-form"
            onSubmit={(d) =>
              run(register ? "register" : "login", values(d), "Signed in.", (r) => signedIn(r.user))
            }
          >
            {register && (
              <Field label="Your name">
                <input name="name" required placeholder="Full name" />
              </Field>
            )}
            <Field label="Username">
              <input
                name="username"
                autoComplete="username"
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="Enter username"
              />
            </Field>
            <Field label="Password">
              <input
                name="password"
                type="password"
                autoComplete={register ? "new-password" : "current-password"}
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter password"
              />
            </Field>
            <button className="primary login-submit" disabled={busy}>
              {register ? "Create account →" : "Continue →"}
            </button>
          </Form>

          <p className="login-switch">
            <button type="button" className="link" onClick={() => setRegister(!register)}>
              {register ? "I already have an account" : "New citizen? Create an account"}
            </button>
          </p>
        </section>
      </main>
    </div>
  );
}

function NotificationBell({ user }) {
  const [open, setOpen] = useState(false);
  const path = user.role === "admin" || user.role === "employee" ? "overview" : user.role === "technician" ? "orders" : "complaints";
  const overview = useData(path);
  const alertCount =
    user.role === "admin" || user.role === "employee"
      ? (overview.data?.high_risk || 0) + (overview.data?.overdue || 0)
      : user.role === "technician"
        ? (overview.data?.filter?.((o) => o.status === "assigned").length || 0)
        : (overview.data?.filter?.((c) => c.status !== "Resolved").length || 0);

  return (
    <div className="popover-wrap">
      <button className="icon-btn" aria-label="Notifications" onClick={() => setOpen(!open)}>
        <Icon name="bell" size={18} />
        {alertCount > 0 && <span className="notif-dot" />}
      </button>
      {open && (
        <div className="popover stack">
          <b>Notifications</b>
          {user.role === "admin" || user.role === "employee" ? (
            <div className="muted">
              <p>{overview.data?.high_risk ?? 0} high-risk assets require attention.</p>
              <p>{overview.data?.overdue ?? 0} overdue inspections.</p>
              <p>{overview.data?.open_orders ?? 0} active work orders.</p>
            </div>
          ) : (
            <div className="muted">
              <p>{alertCount} active items in your queue.</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function App() {
  const [me, setMe] = useState(null);
  const [tab, setTab] = useState(null);
  const [selected, select] = useState(null);
  const [chatOpen, setChatOpen] = useState(true);
  const [message, setMessage] = useState("");
  const timer = useRef();
  const toast = (text) => {
    setMessage(text);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setMessage(""), 4000);
  };

  const signedIn = (user) => {
    select(null);
    setMe((m) => ({ ...m, user }));
    setTab(user && NAV[user.role][0][0]);
  };

  useEffect(() => {
    api("me")
      .then((m) => {
        setMe(m);
        if (m.user) setTab(NAV[m.user.role][0][0]);
      })
      .catch((e) => toast(e.message));
  }, []);

  const user = me?.user;
  const openAsset = (id) => {
    select(id);
    setTab("assets");
  };

  const views = user && {
    dashboard:
      user.role === "public" ? (
        <CitizenDashboard user={user} go={setTab} openChat={() => setChatOpen(true)} />
      ) : user.role === "admin" ? (
        <AdminAnalytics mapsKey={me.maps_key} openAsset={openAsset} />
      ) : (
        <OfficerDashboard mapsKey={me.maps_key} go={setTab} openAsset={openAsset} />
      ),
    report: <Report go={setTab} mapsKey={me.maps_key} openChat={() => setChatOpen(true)} />,
    track: <Complaints />,
    profile: <Profile user={user} />,
    jobs: <Jobs user={user} />,
    verify: <Verify ai={me.ai} />,
    assets: <Assets user={user} types={me.types} selected={selected} select={select} />,
    map: <MapView user={user} mapsKey={me.maps_key} open={openAsset} />,
    schedule: <Schedule />,
    orders: <Orders />,
    users: <Users />,
    agent: <AgentLog ai={me.ai} go={setTab} />,
    settings: <Settings ai={me.ai} mapsKey={me.maps_key} />,
  };

  const doLogout = async () => {
    await api("logout", {}).catch(() => {});
    signedIn(null);
  };

  return (
    <Toast.Provider value={toast}>
      {me && !user && <Login signedIn={signedIn} />}
      {user && (
        <div className={`shell ${chatOpen ? "with-assistant" : ""}`}>
          <aside className="sidebar">
            <Brand />
            <nav className="side-nav">
              {NAV[user.role].map(([key, label, icon]) => (
                <button
                  key={key}
                  className="side-btn"
                  aria-current={tab === key ? "page" : undefined}
                  onClick={() => setTab(key)}
                >
                  <Icon name={icon} size={17} />
                  <span>{label}</span>
                </button>
              ))}
            </nav>
            <div className="side-footer">
              <button className="side-btn" onClick={doLogout}>
                <Icon name="logout" size={17} />
                <span>Logout</span>
              </button>
            </div>
          </aside>

          <div className="workspace">
            <header className="topbar">
              <div className="muted" style={{ textTransform: "capitalize" }}>
                WardSense · {user.role === "public" ? "Citizen Portal" : `${user.role} Workspace`}
              </div>
              <div className="row">
                {!chatOpen && (
                  <button className="btn-sm primary" onClick={() => setChatOpen(true)}>
                    <Icon name="ai" size={15} /> AI Assistant
                  </button>
                )}
                <NotificationBell user={user} />
                <div className="user-chip">
                  <div className="avatar">{user.username[0]}</div>
                  <span>{user.username}</span>
                </div>
              </div>
            </header>
            {views[tab]}
          </div>

          <AssistantPanel user={user} ai={me.ai} open={chatOpen} onClose={() => setChatOpen(false)} />
        </div>
      )}
      {message && <div id="toast" role="status">{message}</div>}
    </Toast.Provider>
  );
}

createRoot(document.getElementById("root")).render(<App />);
