import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Kharcha — AI Expense Agent",
  description: "Bank & UPI alerts -> tagged transactions -> grounded SIP insights",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">{children}</body>
    </html>
  );
}
