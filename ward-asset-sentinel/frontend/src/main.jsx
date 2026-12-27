import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, useData } from "./api";
import { AssistantPanel, Field, Form, Icon, Toast, useAction, values } from "./common";
import { CitizenDashboard, ComplaintMapView, Complaints, Profile, Report } from "./public";
import { Assets, Jobs, MapView, OfficerDashboard, Schedule, Verify } from "./staff";
import { AdminAnalytics, AgentLog, Orders, RiskPolicy, Settings, Users } from "./admin";
import { isPhotoCheckSupported } from "./policyContract";

const NAV = {
  public: [
    ["dashboard", "Dashboard", "dashboard"],
    ["track", "My Complaints", "complaints"],
    ["complaint_map", "Complaint Map", "pin"],
    ["report", "Report Issue", "report"],
    ["profile", "Profile", "profile"],
  ],
  employee: [
    ["dashboard", "Dashboard", "dashboard"],
    ["track", "Complaints", "complaints"],
    ["complaint_map", "Complaint Map", "pin"],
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
    ["complaint_map", "Complaint Map", "pin"],
    ["orders", "Work Orders", "orders"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule", "clock"],
    ["map", "Risk Map", "map"],
    ["agent", "AI Agent", "ai"],
    ["settings", "Settings", "settings"],
  ],
  super_admin: [
    ["dashboard", "Dashboard", "dashboard"],
    ["policy", "Risk Policy", "shield"],
    ["users", "Users", "users"],
    ["assets", "Assets", "assets"],
    ["complaint_map", "Complaint Map", "pin"],
    ["orders", "Work Orders", "orders"],
    ["verify", "Verify Work", "check"],
    ["schedule", "Schedule", "clock"],
    ["map", "Risk Map", "map"],
    ["agent", "AI Agent", "ai"],
    ["settings", "Settings", "settings"],
  ],
};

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
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [infoTab, setInfoTab] = useState("home");
  const [busy, run] = useAction();

  const toggleMode = () => {
    setRegister(!register);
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
                OpenStreetMap GIS visualization, and AI-assisted triage.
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
              <h2>Contact &amp; Account Access</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                Municipal staff, technicians, and supervisors receive account credentials from their WardSense administrator.
                Citizens may register directly using the account creation link on the sign-in panel.
              </p>
            </div>
          )}
        </div>

        <section className="login-card" aria-label="Sign in panel">
          <div style={{ marginBottom: 18 }}>
            <h2>{register ? "Create Citizen Account" : "Welcome back to WardSense"}</h2>
            <p className="muted" style={{ marginTop: 6 }}>
              {register ? "Register to report and track ward issues." : "Sign in with your account credentials to access your workspace."}
            </p>
          </div>

          <Form
            className="stack login-form"
            onSubmit={(d) =>
              run(register ? "register" : "login", values(d), "Signed in.", (r) => signedIn(r.user))
            }
          >
            {register && (
              <>
                <Field label="Your name">
                  <input name="name" required placeholder="Full name" />
                </Field>
                <Field label="Email (optional)">
                  <input name="email" type="email" placeholder="name@example.com" />
                </Field>
                <Field label="Phone (optional)">
                  <input name="phone" type="tel" placeholder="+91 9876543210" />
                </Field>
              </>
            )}
            <Field label={register ? "Username (optional if email provided)" : "Username or Email"}>
              <input
                name="username"
                autoComplete="username"
                required={!register}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder={register ? "Choose username" : "Enter username or email"}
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
            {register && (
              <Field label="Confirm password">
                <input
                  name="confirm_password"
                  type="password"
                  autoComplete="new-password"
                  required
                  placeholder="Re-enter password"
                />
              </Field>
            )}
            <button className="primary login-submit" disabled={busy}>
              {register ? "Create account" : "Sign In"}
            </button>
          </Form>

          <p className="login-switch">
            <button type="button" className="link" onClick={toggleMode}>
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
  const isStaff = user.role === "admin" || user.role === "super_admin" || user.role === "employee";
  const path = isStaff ? "overview" : user.role === "technician" ? "orders" : "complaints";
  const overview = useData(path);
  const alertCount =
    isStaff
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
          {isStaff ? (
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

function ForcePasswordChange({ user, onCompleted, onLogout }) {
  const [busy, run] = useAction();
  return (
    <div className="login-page" style={{ alignItems: "center", justifyContent: "center" }}>
      <section className="login-card" style={{ maxWidth: 440, width: "100%" }}>
        <h2>Password Update Required</h2>
        <p className="muted" style={{ marginTop: 6 }}>
          Welcome {user.name}. Your account uses a temporary password and must be updated before continuing.
        </p>
        <Form
          className="stack login-form"
          onSubmit={(d) =>
            run(
              "change-password",
              values(d),
              "Password updated.",
              (res) => onCompleted(res?.user || { ...user, must_change_password: false }),
            )
          }
        >
          <Field label="Current / temporary password">
            <input name="current_password" type="password" required />
          </Field>
          <Field label="New password (8+ chars, letters & numbers)">
            <input name="new_password" type="password" minLength={8} required />
          </Field>
          <Field label="Confirm new password">
            <input name="confirm_password" type="password" minLength={8} required />
          </Field>
          <div className="row between">
            <button type="button" onClick={onLogout} disabled={busy}>Logout</button>
            <button className="primary" disabled={busy}>Update Password</button>
          </div>
        </Form>
      </section>
    </div>
  );
}

function App() {
  const [me, setMe] = useState(null);
  const [tab, setTab] = useState(null);
  const [selected, select] = useState(null);
  const [selectedComplaintId, selectComplaint] = useState(null);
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
    api("me").then((m) => setMe(m)).catch(() => {});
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
  const openComplaintOnMap = (id) => {
    selectComplaint(id);
    setTab("complaint_map");
  };

  const views = user && {
    dashboard:
      user.role === "public" ? (
        <CitizenDashboard user={user} go={setTab} openChat={() => setChatOpen(true)} />
      ) : user.role === "admin" || user.role === "super_admin" ? (
        <AdminAnalytics openAsset={openAsset} />
      ) : (
        <OfficerDashboard go={setTab} openAsset={openAsset} />
      ),
    report: <Report go={setTab} openChat={() => setChatOpen(true)} />,
    track: <Complaints go={setTab} openOnMap={openComplaintOnMap} />,
    complaint_map: (
      <ComplaintMapView
        go={setTab}
        selectedComplaintId={selectedComplaintId}
        selectComplaint={selectComplaint}
      />
    ),
    profile: <Profile user={user} />,
    jobs: <Jobs user={user} />,
    verify: <Verify ai={me.ai} storageBackend={me.storage_backend} photoCheckSupported={isPhotoCheckSupported(me)} user={user} />,
    assets: <Assets user={user} types={me.types} selected={selected} select={select} />,
    map: <MapView user={user} open={openAsset} />,
    schedule: <Schedule />,
    orders: <Orders user={user} />,
    users: <Users currentUser={user} />,
    policy: user.role === "super_admin" ? <RiskPolicy user={user} /> : null,
    agent: <AgentLog ai={me.ai} go={setTab} openChat={() => setChatOpen(true)} />,
    settings: <Settings ai={me.ai} user={user} onSettingsSaved={(settings) => setMe((m) => ({ ...m, settings }))} />,
  };

  const doLogout = async () => {
    await api("logout", {}).catch(() => {});
    signedIn(null);
  };

  return (
    <Toast.Provider value={toast}>
      {me && !user && <Login signedIn={signedIn} />}
      {user && user.must_change_password && (
        <ForcePasswordChange
          user={user}
          onCompleted={(updated) => signedIn(updated)}
          onLogout={doLogout}
        />
      )}
      {user && !user.must_change_password && (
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
                {me.settings?.ward_label || "WardSense"} · {user.role === "public" ? "Citizen Portal" : `${user.role.replace("_", " ")} Workspace`}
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
