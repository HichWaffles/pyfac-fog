// Making an invite file for one person, from the orchestrator view.
import React, { useState } from "react";

export function Invite() {
  const [name, setName] = useState("");
  const [msg, setMsg] = useState<React.ReactNode>(null);
  const valid = /^[A-Za-z0-9][A-Za-z0-9-]{0,40}$/.test(name);
  async function make(e: React.FormEvent) {
    e.preventDefault();
    if (!valid) return;
    setMsg(null);
    try {
      const r = await fetch("/api/invite", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      if (!r.ok) throw new Error((await r.json()).error || r.statusText);
      const url = URL.createObjectURL(await r.blob());
      const a = Object.assign(document.createElement("a"), { href: url, download: `${name}.invite` });
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setMsg(
        <>
          Saved <b className="font-medium text-white">{name}.invite</b>. Valid 14 days, one use.
        </>,
      );
      setName("");
    } catch (err) {
      setMsg(
        <span className="text-red-200" role="alert">
          {(err as Error).message}
        </span>,
      );
    }
  }
  return (
    <form onSubmit={make}>
      <div className="flex flex-wrap gap-2">
        <label className="sr-only" htmlFor="invite-name">
          Their name
        </label>
        <input
          id="invite-name"
          value={name}
          onChange={(e) => setName(e.target.value.trim())}
          placeholder="name"
          autoComplete="off"
          className="glass-soft h-11 min-w-0 flex-1 rounded-lg border-blue-300/20 px-3 text-base text-blue-50 placeholder:text-blue-200/40"
        />
        <button className="btn-primary" disabled={!valid}>
          Create
        </button>
      </div>
      <div className="mt-3 min-h-[1.25em] text-sm text-blue-200/75" aria-live="polite">
        {msg}
      </div>
    </form>
  );
}
