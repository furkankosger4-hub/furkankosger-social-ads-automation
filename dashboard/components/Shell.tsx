"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

import { api, setCsrf } from "@/lib/api";

type Me = { subject: string; kind: string; csrf: string | null; dry_run: boolean; env: string; currency: string };

const MeContext = createContext<Me | null>(null);
export const useMe = () => useContext(MeContext);

const NAV = [
  { href: "/", label: "Genel bakış" },
  { href: "/approvals", label: "Onaylar" },
  { href: "/campaigns", label: "Kampanyalar" },
  { href: "/calendar", label: "İçerik takvimi" },
  { href: "/community", label: "Topluluk" },
  { href: "/audit", label: "Denetim kaydı" },
  { href: "/safety", label: "Güvenlik" },
];

export function Shell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const isLogin = pathname.startsWith("/login");

  useEffect(() => {
    if (isLogin) return;
    api<Me>("/auth/me")
      .then((m) => {
        setCsrf(m.csrf);
        setMe(m);
      })
      .catch(() => undefined); // 401 → api() girişe yönlendirir
  }, [isLogin]);

  if (isLogin) return <>{children}</>;
  if (!me) return <p className="boot muted">Oturum doğrulanıyor…</p>;

  const logout = async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined);
    setCsrf(null);
    router.replace("/login");
  };

  return (
    <MeContext.Provider value={me}>
      <div className="layout">
        <aside className="sidebar">
          <div className="brand">Sosyal Reklam<br />Otomasyonu</div>
          <nav>
            {NAV.map((n) => (
              <Link key={n.href} href={n.href}
                    className={(n.href === "/" ? pathname === "/" : pathname.startsWith(n.href)) ? "active" : ""}>
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="sidebar-foot">
            <div className="muted small">{me.subject}</div>
            <button className="link" onClick={logout}>Çıkış</button>
          </div>
        </aside>
        <main className="main">
          {me.dry_run ? (
            <div className="banner banner-info" data-testid="mode-banner">
              DRY_RUN modu — platformlara hiçbir gerçek yazma yapılmaz; tüm aksiyonlar simüle edilir.
            </div>
          ) : (
            <div className="banner banner-danger" data-testid="mode-banner">
              CANLI MOD — onaylar gerçek harcama ve paylaşım üretir.
            </div>
          )}
          {children}
        </main>
      </div>
    </MeContext.Provider>
  );
}
