import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, useData } from "./api";
import { AssistantPanel, Field, Form, Icon, PasswordInput, Pill, Toast, useAction, values } from "./common";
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

const ROLE_LABELS = {
  public: "Customer",
  employee: "Employee",
  technician: "Technician",
  admin: "Admin",
};

function Brand() {
  return (
    <div className="brand">
      <div className="brand-mark"><Icon name="logo" size={20} /></div>
      <div>
        <div className="brand-name">WardSense</div>
        <div className="brand-tag">Smart Ward. Safer City.</div>
      </div>
    </div>
  );
}

function validatePasswordClient(pw) {
  if (!pw || pw.length < 8) return "Password must be at least 8 characters.";
  if (!/[A-Za-z]/.test(pw) || !/[0-9]/.test(pw)) return "Password must include at least one letter and one number.";
  return "";
}

function AuthShell({ infoTab, setInfoTab, children }) {
  return (
    <div className="landing-wrap">
      <div className="landing-bg" />

      <header className="landing-header">
        <Brand />
        <nav className="landing-nav">
          {[["home", "Home"], ["about", "About"], ["services", "Services"], ["contact", "Contact"]].map(([k, label]) => (
            <button key={k} type="button" className={infoTab === k ? "active" : ""} onClick={() => setInfoTab(k)}>{label}</button>
          ))}
        </nav>
      </header>

      <main className="landing-main">
        <div>
          <h1 className="hero-title">Risk-Based Inspection and Maintenance for Public Infrastructure</h1>
          <p className="hero-sub">Monitor · Assess · Maintain · Serve</p>

          {infoTab === "home" && (
            <div className="hero-features">
              <div className="feature-tile">
                <div className="feature-icon"><Icon name="report" size={20} /></div>
                <b>Report Issues</b>
                <span className="muted">Geo-tagged citizen complaints with photos</span>
              </div>
              <div className="feature-tile">
                <div className="feature-icon"><Icon name="trend" size={20} /></div>
                <b>Track Progress</b>
                <span className="muted">Real-time work orders &amp; field verification</span>
              </div>
              <div className="feature-tile">
                <div className="feature-icon"><Icon name="shield" size={20} /></div>
                <b>Ensure Safety</b>
                <span className="muted">Rule-enforced AI risk scoring &amp; dispatch</span>
              </div>
            </div>
          )}
          {infoTab === "about" && (
            <div className="panel">
              <h2>About WardSense</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                WardSense prioritizes municipal assets using a transparent 100-point risk model, recurring-failure detection,
                Google Maps ward visualization, and Gemini-assisted triage.
              </p>
            </div>
          )}
          {infoTab === "services" && (
            <div className="panel">
              <h2>Monitored Infrastructure</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                Streetlights, Water Pumps, Storm Drains, Road Segments, Public Toilets, CCTV Cameras, Park Equipment, and Fire Extinguishers.
              </p>
            </div>
          )}
          {infoTab === "contact" && (
            <div className="panel">
              <h2>Ward Support Desk</h2>
              <p className="muted" style={{ marginTop: 8 }}>
                Customers can create an account directly from the sign-in screen. Municipal employees and field technicians receive their login credentials from a Ward Administrator.
              </p>
            </div>
          )}
        </div>

        {children}
      </main>
    </div>
  );
}

function Login({ signedIn, onGoRegister, notice, prefillIdentifier }) {
  const [identifier, setIdentifier] = useState(prefillIdentifier || "");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const [infoTab, setInfoTab] = useState("home");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [forgotOpen, setForgotOpen] = useState(false);

  useEffect(() => {
    if (prefillIdentifier) setIdentifier(prefillIdentifier);
  }, [prefillIdentifier]);

  const submit = async (e) => {
    e.preventDefault();
    const idTrimmed = identifier.trim();
    if (!idTrimmed) {
      setError("Please enter your email address or username.");
      return;
    }
    if (!password) {
      setError("Please enter your password.");
      return;
    }
    setError("");
    setBusy(true);
    try {
      const res = await api("login", { identifier: idTrimmed, password, remember });
      signedIn(res.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell infoTab={infoTab} setInfoTab={setInfoTab}>
      <section className="login-card">
        <div className="row" style={{ gap: 10, marginBottom: 4 }}>
          <div className="auth-badge"><Icon name="lock" size={16} /></div>
          <div>
            <h2>Sign in to WardSense</h2>
            <p className="muted">One portal for citizens, officers, technicians, and admins</p>
          </div>
        </div>

        {notice && <div className="auth-alert success" role="status">{notice}</div>}
        {error && <div className="auth-alert error" role="alert">{error}</div>}

        <form className="stack" style={{ marginTop: 14 }} onSubmit={submit} noValidate>
          <Field label="Email address or username">
            <input
              name="identifier"
              autoComplete="username"
              required
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder="name@example.com or username"
            />
          </Field>

          <PasswordInput
            label="Password"
            name="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            placeholder="Enter your password"
          />

          <div className="row between" style={{ fontSize: 13 }}>
            <label className="row" style={{ gap: 7, cursor: "pointer" }}>
              <input
                type="checkbox"
                name="remember"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
              />
              <span className="muted">Remember me</span>
            </label>
            <button type="button" className="link" style={{ fontSize: 13 }} onClick={() => setForgotOpen(true)}>
              Forgot password?
            </button>
          </div>

          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Signing in…" : "Sign In →"}
          </button>
        </form>

        <div className="auth-divider">
          <span className="muted">Don&apos;t have an account?</span>{" "}
          <button type="button" className="link" onClick={onGoRegister}>
            Create Customer Account
          </button>
        </div>
      </section>

      {forgotOpen && (
        <div className="modal-backdrop" onClick={() => setForgotOpen(false)}>
          <div className="panel modal-card stack" onClick={(e) => e.stopPropagation()}>
            <div className="row between">
              <h2>Password Assistance</h2>
              <button type="button" className="btn-sm" onClick={() => setForgotOpen(false)}>Close</button>
            </div>
            <p className="muted">
              Automated email password reset is not configured on this server.
            </p>
            <p className="muted">
              If you are an <b>Employee</b> or <b>Technician</b>, ask your Ward Administrator to issue a temporary password reset from User Management. If you are a <b>Customer</b>, contact the municipal ward support desk or register a new account.
            </p>
          </div>
        </div>
      )}
    </AuthShell>
  );
}

function RegisterCustomer({ onBackToLogin, onRegistered }) {
  const [infoTab, setInfoTab] = useState("home");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const pwIssue = password ? validatePasswordClient(password) : "";

  const submit = async (e) => {
    e.preventDefault();
    if (!name.trim()) return setError("Please enter your full name.");
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) return setError("Please enter a valid email address.");
    const digits = phone.replace(/\D/g, "");
    if (digits.length < 7 || digits.length > 15) return setError("Please enter a valid phone number (7 to 15 digits).");
    const strengthErr = validatePasswordClient(password);
    if (strengthErr) return setError(strengthErr);
    if (password !== confirmPassword) return setError("Passwords do not match.");

    setError("");
    setBusy(true);
    try {
      await api("register", {
        name: name.trim(),
        email: email.trim().toLowerCase(),
        phone: phone.trim(),
        password,
        confirm_password: confirmPassword,
        auto_login: false,
      });
      onRegistered(email.trim().toLowerCase());
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthShell infoTab={infoTab} setInfoTab={setInfoTab}>
      <section className="login-card">
        <div className="row" style={{ gap: 10, marginBottom: 4 }}>
          <div className="auth-badge"><Icon name="profile" size={16} /></div>
          <div>
            <h2>Create Customer Account</h2>
            <p className="muted">Register as a citizen to report and track ward issues</p>
          </div>
        </div>

        {error && <div className="auth-alert error" role="alert">{error}</div>}

        <form className="stack" style={{ marginTop: 12 }} onSubmit={submit} noValidate>
          <Field label="Full Name">
            <input
              name="name"
              autoComplete="name"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Priya Sharma"
            />
          </Field>

          <Field label="Email Address">
            <input
              name="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
            />
          </Field>

          <Field label="Phone Number">
            <input
              name="phone"
              type="tel"
              autoComplete="tel"
              required
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="e.g. +91 98765 43210"
            />
          </Field>

          <div>
            <PasswordInput
              label="Password"
              name="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              placeholder="At least 8 chars with letters & numbers"
            />
            <div className="muted" style={{ fontSize: 11.5, marginTop: 4, color: pwIssue ? "#fcd34d" : password ? "#86efac" : undefined }}>
              {pwIssue || (password ? "Password meets requirements." : "Minimum 8 characters, including letters and numbers.")}
            </div>
          </div>

          <PasswordInput
            label="Confirm Password"
            name="confirm_password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            autoComplete="new-password"
            placeholder="Re-enter your password"
          />

          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Creating Account…" : "Create Account →"}
          </button>
        </form>

        <div className="auth-divider">
          <button type="button" className="link" onClick={onBackToLogin}>
            ← Back to Login
          </button>
        </div>
      </section>
    </AuthShell>
  );
}

function ChangePasswordScreen({ user, onChanged, onLogout }) {
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    if (!currentPassword) return setError("Enter your current temporary password.");
    const strengthErr = validatePasswordClient(newPassword);
    if (strengthErr) return setError(strengthErr);
    if (newPassword !== confirmPassword) return setError("New passwords do not match.");
    if (newPassword === currentPassword) return setError("New password must differ from the temporary password.");

    setError("");
    setBusy(true);
    try {
      const res = await api("change-password", {
        current_password: currentPassword,
        new_password: newPassword,
        confirm_password: confirmPassword,
      });
      onChanged(res.user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="landing-wrap" style={{ justifyContent: "center", alignItems: "center", padding: 24 }}>
      <div className="landing-bg" />
      <section className="login-card" style={{ position: "relative", zIndex: 2, maxWidth: 440, width: "100%" }}>
        <div className="row" style={{ gap: 10, marginBottom: 6 }}>
          <div className="auth-badge"><Icon name="lock" size={16} /></div>
          <div>
            <h2>Update Temporary Password</h2>
            <p className="muted">Signed in as <b>{user.name}</b> ({ROLE_LABELS[user.role] || user.role})</p>
          </div>
        </div>
        <p className="muted" style={{ marginTop: 6 }}>
          For security, you must replace your administrator-issued temporary password before accessing your workspace.
        </p>

        {error && <div className="auth-alert error" role="alert">{error}</div>}

        <form className="stack" style={{ marginTop: 14 }} onSubmit={submit} noValidate>
          <PasswordInput
            label="Current Temporary Password"
            name="current_password"
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            autoComplete="current-password"
          />
          <PasswordInput
            label="New Password"
            name="new_password"
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            autoComplete="new-password"
            placeholder="At least 8 chars with letters & numbers"
          />
          <PasswordInput
            label="Confirm New Password"
            name="confirm_password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            autoComplete="new-password"
          />
          <button type="submit" className="primary" disabled={busy}>
            {busy ? "Updating…" : "Update Password & Continue →"}
          </button>
        </form>

        <div className="auth-divider">
          <button type="button" className="link" onClick={onLogout}>Sign out</button>
        </div>
      </section>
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

function getInitialAuthView() {
  const path = window.location.pathname;
  const hash = window.location.hash.replace(/^#\/?/, "");
  if (path === "/register" || hash === "register") return "register";
  return "login";
}

function App() {
  const [me, setMe] = useState(null);
  const [authView, setAuthView] = useState(getInitialAuthView);
  const [authNotice, setAuthNotice] = useState("");
  const [prefillId, setPrefillId] = useState("");
  const [tab, setTab] = useState(null);
  const [selected, select] = useState(null);
  const [chatOpen, setChatOpen] = useState(true);
  const [message, setMessage] = useState("");
  const timer = useRef();
  const userRef = useRef(null);
  userRef.current = me?.user ?? null;
  const toast = (text) => {
    setMessage(text);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setMessage(""), 4000);
  };

  const resolveTab = (user, requested) => {
    if (!user) return null;
    const allowed = NAV[user.role].map(([k]) => k);
    return allowed.includes(requested) ? requested : allowed[0];
  };

  const navigateTab = (nextTab) => {
    const currentUser = userRef.current;
    if (!currentUser) return;
    const allowed = NAV[currentUser.role].map(([k]) => k);
    if (!allowed.includes(nextTab)) {
      toast("Access restricted for your role.");
      const fallback = allowed[0];
      setTab(fallback);
      window.location.hash = `#/${fallback}`;
      return;
    }
    setTab(nextTab);
    window.location.hash = `#/${nextTab}`;
  };

  const signedIn = (user) => {
    select(null);
    setAuthNotice("");
    userRef.current = user;
    setMe((m) => ({ ...m, user }));
    if (user) {
      const target = NAV[user.role][0][0];
      setTab(target);
      window.location.hash = user.must_change_password ? "#/change-password" : `#/${target}`;
      toast(`Welcome, ${user.name}!`);
    } else {
      setTab(null);
      setAuthView("login");
      window.location.hash = "#/login";
    }
  };

  useEffect(() => {
    api("me")
      .then((m) => {
        userRef.current = m.user ?? null;
        setMe(m);
        if (m.user) {
          const hashTab = window.location.hash.replace(/^#\/?/, "");
          const resolved = resolveTab(m.user, hashTab);
          if (hashTab && hashTab !== resolved && !["login", "register", "change-password"].includes(hashTab)) {
            toast("Access restricted: redirected to your workspace.");
          }
          setTab(resolved);
          window.location.hash = m.user.must_change_password ? "#/change-password" : `#/${resolved}`;
        } else {
          const initial = getInitialAuthView();
          setAuthView(initial);
        }
      })
      .catch((e) => toast(e.message));
  }, []);

  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash.replace(/^#\/?/, "");
      const currentUser = userRef.current;
      if (!currentUser) {
        if (h === "register") setAuthView("register");
        else {
          setAuthView("login");
          if (h && h !== "login") window.location.hash = "#/login";
        }
        return;
      }
      if (currentUser.must_change_password) {
        if (h !== "change-password") window.location.hash = "#/change-password";
        return;
      }
      const allowed = NAV[currentUser.role].map(([k]) => k);
      if (["login", "register", "change-password"].includes(h)) {
        const fallback = allowed[0];
        setTab(fallback);
        window.location.hash = `#/${fallback}`;
        return;
      }
      if (h && !allowed.includes(h)) {
        toast("Access restricted: you do not have permission for that page.");
        setTab(allowed[0]);
        window.location.hash = `#/${allowed[0]}`;
      } else if (h && allowed.includes(h)) {
        setTab(h);
      }
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const user = me?.user;
  const openAsset = (id) => {
    select(id);
    navigateTab("assets");
  };

  const views = user && {
    dashboard:
      user.role === "public" ? (
        <CitizenDashboard user={user} go={navigateTab} openChat={() => setChatOpen(true)} />
      ) : user.role === "admin" ? (
        <AdminAnalytics mapsKey={me.maps_key} openAsset={openAsset} />
      ) : (
        <OfficerDashboard mapsKey={me.maps_key} go={navigateTab} openAsset={openAsset} />
      ),
    report: <Report go={navigateTab} mapsKey={me.maps_key} openChat={() => setChatOpen(true)} />,
    track: <Complaints />,
    profile: <Profile user={user} />,
    jobs: <Jobs user={user} />,
    verify: <Verify ai={me.ai} />,
    assets: <Assets user={user} types={me.types} selected={selected} select={select} />,
    map: <MapView user={user} mapsKey={me.maps_key} open={openAsset} />,
    schedule: <Schedule />,
    orders: <Orders />,
    users: <Users />,
    agent: <AgentLog ai={me.ai} go={navigateTab} />,
    settings: <Settings ai={me.ai} mapsKey={me.maps_key} />,
  };

  const doLogout = async () => {
    await api("logout", {}).catch(() => {});
    signedIn(null);
  };

  return (
    <Toast.Provider value={toast}>
      {me && !user && authView === "login" && (
        <Login
          signedIn={signedIn}
          notice={authNotice}
          prefillIdentifier={prefillId}
          onGoRegister={() => {
            setAuthNotice("");
            setAuthView("register");
            window.location.hash = "#/register";
          }}
        />
      )}
      {me && !user && authView === "register" && (
        <RegisterCustomer
          onBackToLogin={() => {
            setAuthView("login");
            window.location.hash = "#/login";
          }}
          onRegistered={(email) => {
            setPrefillId(email);
            setAuthNotice("Customer account created successfully! Please sign in below.");
            setAuthView("login");
            window.location.hash = "#/login";
          }}
        />
      )}
      {user && user.must_change_password && (
        <ChangePasswordScreen
          user={user}
          onChanged={(updatedUser) => {
            userRef.current = updatedUser;
            setMe((m) => ({ ...m, user: updatedUser }));
            const target = NAV[updatedUser.role][0][0];
            setTab(target);
            window.location.hash = `#/${target}`;
            toast("Password updated.");
          }}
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
                  onClick={() => navigateTab(key)}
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
                WardSense · {user.role === "public" ? "Customer Portal" : `${user.role} Workspace`}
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
