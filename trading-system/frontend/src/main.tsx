import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink, Navigate, Route, Routes } from "react-router-dom";
import { api, getToken, setToken } from "./api";
import { useEvents } from "./hooks";
import { Challenge } from "./pages/Challenge";
import { Dashboard } from "./pages/Dashboard";
import { Experimental } from "./pages/Experimental";
import { FixedTime } from "./pages/FixedTime";
import { History } from "./pages/History";
import { Market } from "./pages/Market";
import { Research } from "./pages/Research";
import { Risk } from "./pages/Risk";
import { Settings } from "./pages/Settings";
import { Strategies } from "./pages/Strategies";
import "./styles.css";

const Login = ({ onLogin }: { onLogin: () => void }) => {
  const [u, setU] = useState("admin");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);
  return (
    <main className="login">
      <form
        className="card"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            const r = await api.post<{ token: string }>("/auth/login", { username: u, password: p });
            setToken(r.token);
            onLogin();
          } catch (x) {
            setErr((x as Error).message);
          }
        }}
      >
        <h1>Trading panel</h1>
        <label>Username<input autoComplete="username" value={u} onChange={(e) => setU(e.target.value)} /></label>
        <label>Password<input type="password" autoComplete="current-password" value={p} onChange={(e) => setP(e.target.value)} /></label>
        <button className="btn primary" type="submit">Sign in</button>
        {err && <p className="error">{err}</p>}
      </form>
    </main>
  );
};

const NAV = [["/", "Dashboard"], ["/market", "Market"], ["/history", "History"], ["/strategies", "Strategies"], ["/research", "Research Lab"], ["/challenge", "Validated Challenge"], ["/experimental", "Experimental Paper"], ["/fixed-time", "Fixed Time Trading"], ["/risk", "Risk"], ["/settings", "Settings"]] as const;

const Shell = () => {
  const events = useEvents();
  return (
    <div className="shell">
      <nav className="side">
        <div className="brand">ATS</div>
        {NAV.map(([to, label]) => <NavLink key={to} to={to} end={to === "/"}>{label}</NavLink>)}
        <button className="btn ghost logout" onClick={() => { setToken(null); window.location.reload(); }}>Sign out</button>
      </nav>
      <main className="content">
        <Routes>
          <Route path="/" element={<Dashboard events={events} />} />
          <Route path="/market" element={<Market />} />
          <Route path="/history" element={<History />} />
          <Route path="/strategies" element={<Strategies />} />
          <Route path="/research" element={<Research />} />
          <Route path="/challenge" element={<Challenge />} />
          <Route path="/experimental" element={<Experimental />} />
          <Route path="/fixed-time" element={<FixedTime />} />
          <Route path="/risk" element={<Risk />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  );
};

const App = () => {
  const [authed, setAuthed] = useState(Boolean(getToken()));
  return authed ? <BrowserRouter><Shell /></BrowserRouter> : <Login onLogin={() => setAuthed(true)} />;
};

createRoot(document.getElementById("root") as HTMLElement).render(<StrictMode><App /></StrictMode>);
