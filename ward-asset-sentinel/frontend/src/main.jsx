import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, useData } from "./api";
import { AssistantPanel, Field, Form, Icon, PasswordInput, ThemeControl, Toast, useAction, values } from "./common";
import { CitizenDashboard, ComplaintMapView, Complaints, Profile, Report } from "./public";
import { Assets, Jobs, MapView, OfficerDashboard, Schedule, Verify } from "./staff";
import { AdminAnalytics, AgentLog, Orders, RiskPolicy, Settings, Users } from "./admin";
import { getNavForRole, getOpsTabsForRole, nextTabIndex, resolveRouteForRole } from "./navigation";
import { isPhotoCheckSupported } from "./policyContract";
import { initTheme } from "./theme";

initTheme();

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
  const [confirmPw, setConfirmPw] = useState("");
  const [infoTab, setInfoTab] = useState("home");
  const [busy, run, formError, clearError, setFormError] = useAction();

  const toggleMode = () => {
    setRegister(!register);
    setPassword("");
    setConfirmPw("");
    clearError();
  };

  return (
    <div className="landing-wrap">
      <div className="landing-bg" />
      <div className="landing-grid-overlay" aria-hidden="true" />

      <header className="landing-header">
        <Brand badge="C2-16" />
        <div className="landing-header-right">
          <nav className="landing-nav" aria-label="Landing navigation">
            {[["home", "Home"], ["about", "About"], ["services", "Services"], ["contact", "Contact"]].map(([k, label]) => (
              <button key={k} type="button" className={infoTab === k ? "active" : ""} onClick={() => setInfoTab(k)}>{label}</button>
            ))}
          </nav>
          <ThemeControl compact />
        </div>
      </header>

      <main className={`landing-main ${register ? "is-register" : ""} ${infoTab !== "home" ? "is-info-active" : ""}`}>
        <div className="hero-column">
          <div className="hero-eyebrow">
            <span className="eyebrow-dot" aria-hidden="true" />
            <span>Municipal Infrastructure Intelligence</span>
          </div>

          <h1 className="hero-title">
            Risk-Based Inspection and Maintenance for <span className="hero-accent">Public Infrastructure</span>
          </h1>
          <p className="hero-sub">
            <span className="hero-sub-pair">Monitor · Assess</span>
            <span className="hero-sub-sep" aria-hidden="true">·</span>
            <span className="hero-sub-pair">Maintain · Serve</span>
          </p>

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

        <section className="login-card" aria-label={register ? "Citizen registration panel" : "Sign in panel"}>
          <div style={{ marginBottom: 14 }}>
            <h2>{register ? "Create Citizen Account" : "Welcome back to WardSense"}</h2>
            <p className="muted" style={{ marginTop: 4 }}>
              {register ? "Register to report and track ward issues." : "Sign in with your account credentials to access your workspace."}
            </p>
          </div>

          {formError && <div role="alert" className="form-error">{formError}</div>}

          <Form
            className="stack login-form"
            onValidationError={(msg) => setFormError(msg)}
            onSubmit={(d) => {
              const payload = values(d);
              if (register && payload.password !== payload.confirm_password) {
                setFormError("Passwords do not match.");
                return;
              }
              run(register ? "register" : "login", payload, "Signed in.", (r) => signedIn(r.user));
            }}
          >
            {register ? (
              <>
                <div className="reg-grid-2">
                  <Field label="Your name">
                    <input name="name" autoComplete="name" required placeholder="Full name" onChange={clearError} />
                  </Field>
                  <Field label="Phone (optional)">
                    <input name="phone" type="tel" autoComplete="tel" placeholder="+91 9876543210" onChange={clearError} />
                  </Field>
                </div>
                <div className="reg-grid-2">
                  <Field label="Email (optional)">
                    <input name="email" type="email" autoComplete="email" placeholder="name@example.com" onChange={clearError} />
                  </Field>
                  <Field label="Username (optional if email provided)">
                    <input
                      name="username"
                      autoComplete="username"
                      value={username}
                      onChange={(e) => { setUsername(e.target.value); clearError(); }}
                      placeholder="Choose username"
                    />
                  </Field>
                </div>
                <div className="reg-grid-2">
                  <Field label="Password">
                    <PasswordInput
                      name="password"
                      autoComplete="new-password"
                      minLength={8}
                      required
                      value={password}
                      onChange={(e) => { setPassword(e.target.value); clearError(); }}
                      placeholder="8+ chars (A-z & 0-9)"
                    />
                  </Field>
                  <Field label="Confirm password">
                    <PasswordInput
                      name="confirm_password"
                      autoComplete="new-password"
                      minLength={8}
                      required
                      value={confirmPw}
                      onChange={(e) => { setConfirmPw(e.target.value); clearError(); }}
                      placeholder="Re-enter password"
                    />
                  </Field>
                </div>
              </>
            ) : (
              <>
                <Field label="Username or Email">
                  <input
                    name="username"
                    autoComplete="username"
                    required
                    value={username}
                    onChange={(e) => { setUsername(e.target.value); clearError(); }}
                    placeholder="Enter username or email"
                  />
                </Field>
                <Field label="Password">
                  <PasswordInput
                    name="password"
                    autoComplete="current-password"
                    required
                    value={password}
                    onChange={(e) => { setPassword(e.target.value); clearError(); }}
                    placeholder="Enter password"
                  />
                </Field>
              </>
            )}
            <button type="submit" className="primary login-submit" disabled={busy}>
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
  const [busy, run, formError, clearError, setFormError] = useAction();
  return (
    <div className="login-page" style={{ alignItems: "center", justifyContent: "center" }}>
      <section className="login-card" aria-label="Password update required" style={{ maxWidth: 440, width: "100%" }}>
        <h2>Password Update Required</h2>
        <p className="muted" style={{ marginTop: 6 }}>
          Welcome {user.name}. Your account uses a temporary password and must be updated before continuing.
        </p>
        {formError && <div role="alert" className="form-error">{formError}</div>}
        <Form
          className="stack login-form"
          onValidationError={(msg) => setFormError(msg)}
          onSubmit={(d) => {
            const payload = values(d);
            if (payload.new_password !== payload.confirm_password) {
              setFormError("New passwords do not match.");
              return;
            }
            run(
              "change-password",
              payload,
              "Password updated.",
              (res) => onCompleted(res?.user || { ...user, must_change_password: false }),
            );
          }}
        >
          <Field label="Current / temporary password">
            <PasswordInput name="current_password" autoComplete="current-password" required onChange={clearError} />
          </Field>
          <Field label="New password (8+ chars, letters & numbers)">
            <PasswordInput name="new_password" autoComplete="new-password" minLength={8} required onChange={clearError} />
          </Field>
          <Field label="Confirm new password">
            <PasswordInput name="confirm_password" autoComplete="new-password" minLength={8} required onChange={clearError} />
          </Field>
          <div className="row between">
            <button type="button" onClick={onLogout} disabled={busy}>Logout</button>
            <button type="submit" className="primary" disabled={busy}>Update Password</button>
          </div>
        </Form>
      </section>
    </div>
  );
}

function useMediaQuery(query) {
  const getMatch = () => (typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia(query).matches : false);
  const [matches, setMatches] = useState(getMatch);
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia(query);
    setMatches(mql.matches);
    const onChange = (e) => setMatches(e.matches);
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}

function getFocusable(container) {
  if (!container) return [];
  return Array.from(
    container.querySelectorAll('a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]):not([type="hidden"]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
  ).filter((el) => el.offsetParent !== null || el.getClientRects().length > 0);
}

function OperationsHub({ user, activeOpsTab, onSelectOpsTab, subViews }) {
  const opsTabs = getOpsTabsForRole(user.role);
  const effectiveKey = opsTabs.some(([k]) => k === activeOpsTab) ? activeOpsTab : (opsTabs[0]?.[0] || null);
  const tabRefs = useRef([]);

  const needsComplaintsCount = user.role === "public" || user.role === "employee";
  const needsOrdersCount = user.role === "technician" || user.role === "employee" || user.role === "admin" || user.role === "super_admin";
  const complaintsState = useData(needsComplaintsCount ? "complaints" : null);
  const ordersState = useData(needsOrdersCount ? (user.role === "employee" ? "orders" : "orders?include_closed=1") : null);

  const badgeCount = (key) => {
    if (key === "track" && Array.isArray(complaintsState.data)) {
      return complaintsState.data.length;
    }
    if (key === "verify" && Array.isArray(ordersState.data)) {
      return ordersState.data.filter((o) => o.status === "review").length;
    }
    if (key === "orders" && Array.isArray(ordersState.data)) {
      return ordersState.data.filter((o) => o.status !== "closed").length;
    }
    if (key === "jobs" && Array.isArray(ordersState.data)) {
      return ordersState.data.filter((o) => o.status === "assigned" || o.status === "in_progress").length;
    }
    return null;
  };

  const handleKeyDown = (idx, e) => {
    const nextIdx = nextTabIndex(idx, opsTabs.length, e.key);
    if (nextIdx === -1) return;
    e.preventDefault();
    const [nextKey] = opsTabs[nextIdx];
    onSelectOpsTab(nextKey);
    tabRefs.current[nextIdx]?.focus();
  };

  const subtitle =
    user.role === "public"
      ? "Track your submitted complaints or report a new street-level infrastructure issue."
      : user.role === "technician"
        ? "Review assigned maintenance tasks, record progress updates, and upload completion proof."
        : "Unified operational queues, field verifications, inspection schedule, and activity logs.";

  return (
    <div className="stack ops-hub">
      <div className="ops-header">
        <div>
          <h1>Operations</h1>
          <p className="muted">{subtitle}</p>
        </div>
      </div>

      <div className="ops-subtabs-wrap">
        <div className="ops-subtabs" role="tablist" aria-label="Operations sections">
          {opsTabs.map(([k, label, icon], idx) => {
            const active = effectiveKey === k;
            const count = badgeCount(k);
            return (
              <button
                key={k}
                ref={(el) => { tabRefs.current[idx] = el; }}
                id={`ops-tab-${k}`}
                type="button"
                role="tab"
                aria-selected={active}
                aria-controls="ops-tabpanel"
                tabIndex={active ? 0 : -1}
                className={`ops-subtab ${active ? "active" : ""}`}
                onClick={() => onSelectOpsTab(k)}
                onKeyDown={(e) => handleKeyDown(idx, e)}
              >
                <Icon name={icon} size={15} />
                <span>{label}</span>
                {count !== null && <span className="ops-count">{count}</span>}
              </button>
            );
          })}
        </div>
      </div>

      <div
        id="ops-tabpanel"
        role="tabpanel"
        aria-labelledby={effectiveKey ? `ops-tab-${effectiveKey}` : undefined}
      >
        {effectiveKey ? subViews[effectiveKey] : null}
      </div>
    </div>
  );
}

const NAV_STORAGE_KEY_PREFIX = "wardsense_nav_v1_";

function readStoredNav(user) {
  try {
    if (!user || typeof window === "undefined" || !window.localStorage) return null;
    const raw = window.localStorage.getItem(`${NAV_STORAGE_KEY_PREFIX}${user.username}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      return resolveRouteForRole(user.role, parsed.opsTab && parsed.tab === "ops" ? parsed.opsTab : parsed.tab, parsed.opsTab);
    }
  } catch {
    return null;
  }
  return null;
}

function writeStoredNav(user, tab, opsTab) {
  try {
    if (!user || typeof window === "undefined" || !window.localStorage) return;
    window.localStorage.setItem(`${NAV_STORAGE_KEY_PREFIX}${user.username}`, JSON.stringify({ tab, opsTab }));
  } catch {
    // Ignore storage quota / privacy mode errors
  }
}

function App() {
  const [me, setMe] = useState(null);
  const [tab, setTab] = useState(null);
  const [opsTab, setOpsTab] = useState(null);
  const [selected, select] = useState(null);
  const [selectedComplaintId, selectComplaint] = useState(null);
  const [chatOpen, setChatOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [toastState, setToastState] = useState({ text: "", tone: "info" });
  const isMobileNav = useMediaQuery("(max-width: 1023px)");
  const isOverlayChat = useMediaQuery("(max-width: 1080px)");
  const timer = useRef();
  const sidebarRef = useRef(null);
  const menuBtnRef = useRef(null);
  const navCloseRef = useRef(null);
  const chatBtnRef = useRef(null);
  const prevChatOpenRef = useRef(false);
  const prevNavOpenRef = useRef(false);
  const toast = (text, tone = "info") => {
    setToastState({ text: String(text || ""), tone: tone === "error" ? "error" : "info" });
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setToastState({ text: "", tone: "info" }), 4000);
  };

  const navigate = (targetKey) => {
    if (!me?.user) return;
    const resolved = resolveRouteForRole(me.user.role, targetKey, opsTab);
    setTab(resolved.tab);
    setOpsTab(resolved.opsTab);
    writeStoredNav(me.user, resolved.tab, resolved.opsTab);
  };

  const signedIn = (user) => {
    select(null);
    setChatOpen(false);
    setNavOpen(false);
    setMe((m) => ({ ...m, user }));
    if (user) {
      const def = resolveRouteForRole(user.role, getNavForRole(user.role)[0][0], null);
      setTab(def.tab);
      setOpsTab(def.opsTab);
      writeStoredNav(user, def.tab, def.opsTab);
    } else {
      setTab(null);
      setOpsTab(null);
    }
    api("me").then((m) => setMe(m)).catch(() => {});
  };

  useEffect(() => {
    api("me")
      .then((m) => {
        setMe(m);
        if (m.user) {
          const restored = readStoredNav(m.user) || resolveRouteForRole(m.user.role, getNavForRole(m.user.role)[0][0], null);
          setTab(restored.tab);
          setOpsTab(restored.opsTab);
        }
      })
      .catch((e) => toast(e.message));
  }, []);

  const user = me?.user;
  const openAsset = (id) => {
    select(id);
    navigate("assets");
  };
  const openComplaintOnMap = (id) => {
    selectComplaint(id);
    navigate("complaint_map");
  };

  const subViews = user && {
    report: <Report go={navigate} openChat={() => setChatOpen(true)} />,
    track: <Complaints go={navigate} openOnMap={openComplaintOnMap} />,
    jobs: <Jobs user={user} />,
    verify: <Verify ai={me.ai} storageBackend={me.storage_backend} photoCheckSupported={isPhotoCheckSupported(me)} user={user} />,
    schedule: <Schedule />,
    orders: <Orders user={user} />,
    agent: <AgentLog ai={me.ai} go={navigate} openChat={() => setChatOpen(true)} />,
  };

  const views = user && {
    dashboard:
      user.role === "public" ? (
        <CitizenDashboard user={user} go={navigate} openChat={() => setChatOpen(true)} />
      ) : user.role === "admin" || user.role === "super_admin" ? (
        <AdminAnalytics openAsset={openAsset} />
      ) : (
        <OfficerDashboard go={navigate} openAsset={openAsset} />
      ),
    ops: (
      <OperationsHub
        user={user}
        activeOpsTab={opsTab}
        onSelectOpsTab={(nextKey) => navigate(nextKey)}
        subViews={subViews}
      />
    ),
    complaint_map: (
      <ComplaintMapView
        go={navigate}
        selectedComplaintId={selectedComplaintId}
        selectComplaint={selectComplaint}
      />
    ),
    profile: <Profile user={user} />,
    assets: <Assets user={user} types={me.types} selected={selected} select={select} />,
    map: <MapView user={user} open={openAsset} />,
    users: <Users currentUser={user} />,
    policy: user.role === "super_admin" ? <RiskPolicy user={user} /> : null,
    settings: <Settings ai={me.ai} user={user} onSettingsSaved={(settings) => setMe((m) => ({ ...m, settings }))} />,
  };

  const doLogout = async () => {
    await api("logout", {}).catch(() => {});
    signedIn(null);
  };

  useEffect(() => {
    if (!isMobileNav && navOpen) setNavOpen(false);
  }, [isMobileNav, navOpen]);

  useEffect(() => {
    const el = sidebarRef.current;
    if (el) {
      el.inert = Boolean(isMobileNav && !navOpen);
    }
  }, [isMobileNav, navOpen, user, tab]);

  useEffect(() => {
    const shouldLockScroll = Boolean((isMobileNav && navOpen) || (isOverlayChat && chatOpen));
    if (!shouldLockScroll) return;
    const scrollY = window.scrollY || window.pageYOffset || 0;
    const prevBodyOverflow = document.body.style.overflow;
    const prevBodyPosition = document.body.style.position;
    const prevBodyTop = document.body.style.top;
    const prevBodyWidth = document.body.style.width;
    const prevHtmlOverflow = document.documentElement.style.overflow;
    document.documentElement.style.overflow = "hidden";
    document.body.style.overflow = "hidden";
    document.body.style.position = "fixed";
    document.body.style.top = `-${scrollY}px`;
    document.body.style.width = "100%";
    return () => {
      document.documentElement.style.overflow = prevHtmlOverflow;
      document.body.style.overflow = prevBodyOverflow;
      document.body.style.position = prevBodyPosition;
      document.body.style.top = prevBodyTop;
      document.body.style.width = prevBodyWidth;
      if (scrollY) window.scrollTo(0, scrollY);
    };
  }, [isMobileNav, navOpen, isOverlayChat, chatOpen]);

  useEffect(() => {
    const wasNavOpen = prevNavOpenRef.current;
    prevNavOpenRef.current = navOpen;
    if (!isMobileNav) return;
    if (!navOpen) {
      if (wasNavOpen) menuBtnRef.current?.focus();
      return;
    }
    const focusTimer = setTimeout(() => navCloseRef.current?.focus(), 30);
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setNavOpen(false);
        return;
      }
      if (e.key === "Tab" && sidebarRef.current) {
        const items = getFocusable(sidebarRef.current);
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && (document.activeElement === first || !sidebarRef.current.contains(document.activeElement))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      clearTimeout(focusTimer);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [navOpen, isMobileNav]);

  useEffect(() => {
    const wasChatOpen = prevChatOpenRef.current;
    prevChatOpenRef.current = chatOpen;
    if (wasChatOpen && !chatOpen) {
      chatBtnRef.current?.focus();
    }
  }, [chatOpen]);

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
          {isMobileNav && navOpen && (
            <div
              className="drawer-backdrop"
              aria-hidden="true"
              onClick={() => setNavOpen(false)}
            />
          )}
          <aside
            id="ward-sidebar"
            ref={sidebarRef}
            className={`sidebar ${isMobileNav && navOpen ? "is-open" : ""}`}
            role={isMobileNav && navOpen ? "dialog" : undefined}
            aria-modal={isMobileNav && navOpen ? "true" : undefined}
            aria-label={isMobileNav ? "Navigation menu" : undefined}
            aria-hidden={isMobileNav && !navOpen ? "true" : undefined}
          >
            <div className="sidebar-head">
              <Brand />
              {isMobileNav && (
                <button
                  ref={navCloseRef}
                  type="button"
                  className="icon-btn drawer-close"
                  aria-label="Close navigation menu"
                  onClick={() => setNavOpen(false)}
                >
                  <Icon name="close" size={18} />
                </button>
              )}
            </div>
            <nav className="side-nav" aria-label="Main navigation">
              {getNavForRole(user.role).map(([key, label, icon]) => (
                <button
                  key={key}
                  type="button"
                  className="side-btn"
                  aria-current={tab === key ? "page" : undefined}
                  onClick={() => {
                    navigate(key);
                    if (isMobileNav) setNavOpen(false);
                  }}
                >
                  <Icon name={icon} size={17} />
                  <span>{label}</span>
                </button>
              ))}
            </nav>
            <div className="side-footer stack" style={{ gap: 10 }}>
              <ThemeControl compact />
              <button type="button" className="side-btn" onClick={doLogout}>
                <Icon name="logout" size={17} />
                <span>Logout</span>
              </button>
            </div>
          </aside>

          <div className="workspace">
            <header className="topbar">
              <div className="topbar-left">
                {isMobileNav && (
                  <button
                    ref={menuBtnRef}
                    type="button"
                    className="icon-btn mobile-nav-toggle"
                    aria-label="Open navigation menu"
                    aria-expanded={navOpen}
                    aria-controls="ward-sidebar"
                    onClick={() => setNavOpen(true)}
                  >
                    <Icon name="menu" size={18} />
                  </button>
                )}
                <div className="muted topbar-title" style={{ textTransform: "capitalize" }}>
                  {me.settings?.ward_label || "WardSense"}
                  <span className="topbar-role"> · {user.role === "public" ? "Citizen Portal" : `${user.role.replace("_", " ")} Workspace`}</span>
                </div>
              </div>
              <div className="row topbar-actions" style={{ flexWrap: "nowrap" }}>
                {!chatOpen && (
                  <button
                    ref={chatBtnRef}
                    type="button"
                    className="btn-sm primary assistant-trigger"
                    aria-label="Open AI Assistant"
                    onClick={() => setChatOpen(true)}
                  >
                    <Icon name="ai" size={15} /> <span className="assistant-trigger-label">AI Assistant</span>
                  </button>
                )}
                <NotificationBell user={user} />
                <div className="user-chip">
                  <div className="avatar">{user.username[0]}</div>
                  <span className="user-chip-name">{user.username}</span>
                </div>
              </div>
            </header>
            {views[tab]}
          </div>

          <AssistantPanel
            user={user}
            ai={me.ai}
            open={chatOpen}
            isOverlay={isOverlayChat}
            onOpen={() => setChatOpen(true)}
            onClose={() => setChatOpen(false)}
          />
        </div>
      )}
      {toastState.text && (
        <div
          id="toast"
          className={toastState.tone === "error" ? "toast-error" : ""}
          role={toastState.tone === "error" ? "alert" : "status"}
          aria-live={toastState.tone === "error" ? "assertive" : "polite"}
        >
          {toastState.text}
        </div>
      )}
    </Toast.Provider>
  );
}

createRoot(document.getElementById("root")).render(<App />);
