import { useEffect, useState } from "react";
import { useI18n } from "../utils/i18n.jsx";
import { request, setApiKey, setRememberKey } from "../utils/api.js";

const inputClass =
  "w-full px-3 py-2 rounded-lg bg-[var(--color-surface-container)] border border-[var(--color-outline-variant)] text-sm text-[var(--color-on-surface)] focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]";

export default function Login() {
  const { t } = useI18n();
  const [mode, setMode] = useState("loading");
  const [reload, setReload] = useState(0);
  const [name, setName] = useState("");
  const [installationKey, setInstallationKey] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    setMode("loading");
    setError("");
    request("/api/v1/auth/setup")
      .then((res) => { if (active) setMode(res.required ? "setup" : "login"); })
      .catch((err) => { if (active) { if (err.status === 404) setMode("login"); else { setMode("unavailable"); setError(err.message); } } });
    return () => { active = false; };
  }, [reload]);

  const submit = async (event) => {
    event.preventDefault();
    if (mode === "loading" || mode === "unavailable") return;
    setBusy(true);
    setError("");
    try {
      if (mode !== "login") {
        if (password !== confirmation) throw new Error(t("login.mismatch"));
        const body = mode === "setup" ? { name, email, password } : { email, password };
        await request(`/api/v1/auth/${mode === "setup" ? "setup" : "recover"}`, {
          method: "POST", body, installationKey,
        });
        setInstallationKey("");
        setConfirmation("");
        setMode("login");
      }
      const res = await request("/api/v1/auth/login", { method: "POST", body: { email, password } });
      setRememberKey(true);
      setApiKey(res.token);
    } catch (err) {
      setError(err.status === 401 && mode === "login" ? t("login.wrong") : err.status === 429 ? t("login.tooMany") : err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[var(--color-surface)] px-4">
      <form aria-busy={mode === "loading"} onSubmit={submit} className="md3-card-elevated w-full max-w-sm p-6 space-y-4">
        <div>
          <h1 data-tour="title" className="text-xl font-bold text-[var(--color-on-surface)]">BormoStats</h1>
          <p className="text-sm text-[var(--color-on-surface-variant)]">{t(mode === "setup" ? "login.setupTitle" : mode === "recover" ? "login.recoverTitle" : "login.title")}</p>
        </div>
        {mode === "setup" && (
          <label data-tour="owner" className="block space-y-1 text-sm">
            <span>{t("login.ownerName")}</span>
            <input required maxLength={200} autoComplete="name" className={inputClass} value={name} onChange={(e) => setName(e.target.value)} />
          </label>
        )}
        {["setup", "recover"].includes(mode) && (
          <label data-tour="key" className="block space-y-1 text-sm">
            <span>{t("login.installationKey")}</span>
            <input type="password" autoComplete="off" required className={inputClass} value={installationKey} onChange={(e) => setInstallationKey(e.target.value)} />
            <span className="block text-xs text-[var(--color-on-surface-variant)]">{t("login.installationHint")}</span>
          </label>
        )}
        <label data-tour="email" className="block space-y-1 text-sm">
          <span>{t("login.email")}</span>
          <input type="email" autoComplete="username" required className={inputClass} value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label data-tour="password" className="block space-y-1 text-sm">
          <span>{t("login.password")}</span>
          <input type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={mode === "login" ? undefined : 8} maxLength={256} required className={inputClass} value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {["setup", "recover"].includes(mode) && (
          <label data-tour="confirm" className="block space-y-1 text-sm">
            <span>{t("login.confirmPassword")}</span>
            <input type="password" autoComplete="new-password" minLength={8} maxLength={256} required className={inputClass} value={confirmation} onChange={(e) => setConfirmation(e.target.value)} />
          </label>
        )}
        {error && <p className="text-sm text-[var(--color-error)]">{error}</p>}
        <button data-tour="submit" type="submit" disabled={busy || mode === "loading" || mode === "unavailable"} className="w-full px-4 py-2 rounded-lg bg-[var(--color-primary)] text-[var(--color-on-primary)] font-semibold disabled:opacity-60">
          {t(mode === "setup" ? "login.createOwner" : mode === "recover" ? "login.savePassword" : "login.submit")}
        </button>
        {mode === "unavailable" && <button data-tour="retry" type="button" className="text-sm underline" onClick={() => setReload((v) => v + 1)}>{t("marketplaceConnections.reload")}</button>}
        {["login", "recover"].includes(mode) && (
          <button data-tour="recover" type="button" disabled={busy} className="text-sm text-[var(--color-primary)] underline" onClick={() => {
            setMode(mode === "login" ? "recover" : "login");
            setError(""); setPassword(""); setConfirmation(""); setInstallationKey("");
          }}>{t(mode === "login" ? "login.forgot" : "login.back")}</button>
        )}
      </form>
    </div>
  );
}
