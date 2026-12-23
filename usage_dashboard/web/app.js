(() => {
  "use strict";

  function pct(value) {
    if (!Number.isFinite(value)) return "—";
    const rounded = Math.round(value);
    return Math.abs(value - rounded) < 0.005 ? `${rounded}%` : `${value.toFixed(2)}%`;
  }

  function duration(seconds) {
    if (!Number.isFinite(seconds)) return null;
    const remaining = Math.max(0, Math.trunc(seconds));
    const minutes = Math.floor(remaining / 60) % 60;
    const hours = Math.floor(remaining / 3600) % 24;
    const days = Math.floor(remaining / 86400);
    if (days) return hours ? `${days}d ${hours}h` : `${days}d`;
    if (hours) return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
    if (minutes) return `${minutes}m`;
    return `${remaining}s`;
  }

  function tone(value) {
    if (!Number.isFinite(value)) return "";
    if (value < 20) return "bad";
    if (value < 50) return "warn";
    return "";
  }

  function date(iso) {
    if (!iso) return null;
    const parsed = new Date(iso);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
  }

  function relative(iso) {
    const parsed = date(iso);
    if (!parsed) return "";
    const seconds = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
    if (seconds < 5) return "just now";
    if (seconds < 60) return `${seconds}s ago`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return `${Math.floor(seconds / 86400)}d ago`;
  }

  function absolute(iso) {
    const parsed = date(iso);
    return parsed ? parsed.toLocaleString() : "";
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  const identities = new Set();
  const emailPattern = /[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+/gi;

  function rememberIdentities(data) {
    // Only identity fields supply names; model and provider names stay readable.
    function remember(value) {
      if (typeof value === "string" && value.trim()) {
        identities.add(value.trim());
        for (const email of value.match(emailPattern) || []) {
          identities.add(email.split("@")[0]);
        }
        const name = value.match(/^(.+?)\s*<[^>]+>$/)?.[1].trim();
        if (name) identities.add(name);
      } else if (value && typeof value === "object") {
        for (const key of ["email", "username", "user_name", "name", "display_name"]) remember(value[key]);
      }
    }
    for (const source of [data, data?.client_device, ...(data?.providers || [])]) {
      for (const key of ["account", "email", "username", "user_name", "user"]) remember(source?.[key]);
    }
  }

  function redact(value) {
    let text = String(value ?? "")
      .replace(emailPattern, "•••")
      .replace(/((?:\/home\/|\/Users\/|[A-Z]:\\Users\\))[^/\\\r\n"'<>]+(?=[/\\])/gi, "$1•••")
      .replace(/((?:\/home\/|\/Users\/|[A-Z]:\\Users\\))[^/\\\s"'<>]+/gi, "$1•••")
      .replace(/(\b(?:user(?:name)?|user_name|login)\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;<>]+)/gi, "$1•••");
    for (const identity of [...identities].sort((a, b) => b.length - a.length)) {
      const escaped = identity.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      text = text.replace(new RegExp(`(^|[^\\p{L}\\p{N}_])${escaped}(?=$|[^\\p{L}\\p{N}_])`, "giu"), "$1•••");
    }
    return text;
  }

  window.UsageUI = { pct, duration, tone, relative, absolute, el, redact, rememberIdentities };
})();
