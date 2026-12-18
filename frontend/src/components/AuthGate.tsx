"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Loader2, Lock, Mail, MessageSquareText, ShieldCheck, Sparkles, UserRound } from "lucide-react";
import Dashboard from "@/components/Dashboard";
import { AuthConfig, Me, SIGNED_OUT_EVENT, kharchaApi, session } from "@/lib/api";

type State = { status: "loading" } | { status: "signed-out" } | { status: "signed-in"; me: Me };

export default function AuthGate() {
  const [state, setState] = useState<State>({ status: "loading" });

  const refreshMe = useCallback(async () => {
    if (!session.get()) {
      setState({ status: "signed-out" });
      return;
    }
    try {
      setState({ status: "signed-in", me: await kharchaApi.me() });
    } catch {
      setState({ status: "signed-out" });
    }
  }, []);

  useEffect(() => {
    refreshMe();
    const onSignedOut = () => setState({ status: "signed-out" });
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, [refreshMe]);

  const signOut = () => {
    session.clear();
    setState({ status: "signed-out" });
  };

  if (state.status === "loading") {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#f7f7f5]">
        <Loader2 className="h-5 w-5 animate-spin text-zinc-400" />
      </div>
    );
  }
  if (state.status === "signed-out") return <SignIn onSignedIn={refreshMe} />;
  return (
    <Dashboard
      me={state.me}
      onMeChange={(me) => setState({ status: "signed-in", me })}
      refreshMe={refreshMe}
      onSignOut={signOut}
    />
  );
}

function SignIn({ onSignedIn }: { onSignedIn: () => void }) {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    kharchaApi
      .authConfig()
      .then(setConfig)
      .catch(() => setError("Can't reach the Kharcha server. Is the backend running?"));
    const err = sessionStorage.getItem("kharcha.authError");
    if (err) {
      setError(err);
      sessionStorage.removeItem("kharcha.authError");
    }
  }, []);

  const guest = async () => {
    setBusy(true);
    try {
      const res = await kharchaApi.guestLogin();
      session.set(res.token);
      onSignedIn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't start a guest session");
    } finally {
      setBusy(false);
    }
  };

  const points = [
    { icon: Mail, text: "Connect Gmail once. Bank alerts are picked up automatically, read-only." },
    { icon: MessageSquareText, text: "Forward bank SMS to your private link, or drop in a statement CSV." },
    { icon: Sparkles, text: "An AI coach that looks up your real numbers before it answers." },
  ];

  return (
    <div className="min-h-screen bg-[#f7f7f5] text-zinc-900">
      <div className="mx-auto grid min-h-screen max-w-6xl grid-cols-1 items-center gap-10 px-5 py-10 lg:grid-cols-2">
        <div>
          <div className="flex items-center gap-2.5">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-500 to-emerald-700 text-lg font-bold text-white shadow-sm">
              ₹
            </div>
            <span className="text-lg font-semibold tracking-tight">Kharcha</span>
          </div>
          <h1 className="mt-8 text-4xl font-semibold tracking-tight sm:text-5xl">Know where every rupee goes.</h1>
          <p className="mt-4 max-w-md text-base leading-relaxed text-zinc-600">
            Kharcha reads your bank and UPI alerts, sorts your spending, and tells you what actually changed, with
            numbers you can check.
          </p>
          <ul className="mt-8 space-y-3">
            {points.map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-start gap-3 text-sm text-zinc-700">
                <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-emerald-100 text-emerald-700">
                  <Icon className="h-3.5 w-3.5" />
                </span>
                {text}
              </li>
            ))}
          </ul>
        </div>

        <div className="rounded-3xl border border-zinc-200 bg-white p-7 shadow-xl shadow-zinc-900/5 sm:p-9">
          <h2 className="text-xl font-semibold tracking-tight">Get started</h2>
          <p className="mt-1 text-sm text-zinc-500">Free while in beta.</p>

          {error && <p className="mt-5 rounded-xl bg-rose-50 px-3.5 py-2.5 text-sm text-rose-700">{error}</p>}

          <div className="mt-6 space-y-3">
            {config?.google_enabled && (
              <a
                href={kharchaApi.googleLoginUrl()}
                className="flex w-full items-center justify-center gap-3 rounded-xl bg-zinc-900 px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-zinc-800"
              >
                <GoogleMark />
                Continue with Google
              </a>
            )}
            {config?.guest_enabled && (
              <button
                onClick={guest}
                disabled={busy}
                className="flex w-full items-center justify-center gap-2 rounded-xl border border-zinc-200 bg-white px-4 py-3 text-sm font-semibold text-zinc-800 transition hover:bg-zinc-50 disabled:opacity-60"
              >
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <UserRound className="h-4 w-4" />}
                Try it without an account
              </button>
            )}
            {!config && !error && (
              <div className="flex justify-center py-4">
                <Loader2 className="h-5 w-5 animate-spin text-zinc-300" />
              </div>
            )}
          </div>

          {config?.guest_enabled && (
            <p className="mt-3 text-center text-xs text-zinc-500">
              Guest data lives in this browser only. Sign in with Google to keep it across devices.
            </p>
          )}

          <div className="mt-8 space-y-2.5 border-t border-zinc-100 pt-6 text-xs text-zinc-500">
            <p className="flex items-start gap-2">
              <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
              Gmail access is read-only and optional. Only the amount, merchant and date of bank alerts are stored, never
              your emails.
            </p>
            <p className="flex items-start gap-2">
              <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
              Disconnect Gmail or delete everything from your account menu at any time.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" className="h-4 w-4" aria-hidden>
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}
