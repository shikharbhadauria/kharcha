"use client";

import { useEffect } from "react";
import { Loader2 } from "lucide-react";
import { session } from "@/lib/api";

const ERRORS: Record<string, string> = {
  access_denied: "Google sign-in was cancelled.",
  gmail_not_granted: "Gmail access wasn't granted. Tick the Gmail box on Google's screen to connect it.",
  email_not_verified: "Your Google email isn't verified.",
  invalid_state: "That sign-in link expired. Please try again.",
  google_exchange_failed: "Google sign-in failed. Please try again.",
};

export default function AuthCallbackPage() {
  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.slice(1));
    const token = params.get("token");
    const error = params.get("error");
    if (token) session.set(token);
    if (params.get("gmail") === "connected") sessionStorage.setItem("kharcha.flash", "gmail-connected");
    if (error) {
      const msg = ERRORS[error] || "Sign-in failed. Please try again.";
      sessionStorage.setItem(token || session.get() ? "kharcha.flashError" : "kharcha.authError", msg);
    }
    window.location.replace("/");
  }, []);

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#f7f7f5]">
      <Loader2 className="h-5 w-5 animate-spin text-zinc-400" />
    </div>
  );
}
