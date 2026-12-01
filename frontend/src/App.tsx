import { useEffect, useState } from "react";
import AdminApp from "./admin/AdminApp";
import { StaffGate } from "./admin/StaffAccess";
import VisitorPage from "./visitor/VisitorPage";
import { DeviceProvider } from './device/DeviceContext';

export default function App() {
  const [path, setPath] = useState(window.location.pathname + window.location.search);
  const legacy = new URLSearchParams(window.location.search).get("page");
  const visitor = path.startsWith("/visit") || legacy === "dialogue";
  useEffect(() => {
    const update = () => setPath(window.location.pathname + window.location.search);
    window.addEventListener("popstate", update);
    window.addEventListener('rdp:navigate', update);
    const url = new URL(window.location.href);
    const oldPage = url.searchParams.get("page");
    if (url.pathname === "/") {
      url.pathname = oldPage === "dialogue" ? "/visit" : oldPage && ["surveys", "review"].includes(oldPage) ? `/admin/${oldPage}` : "/admin";
      url.searchParams.delete("page");
      window.history.replaceState(null, "", url);
      setPath(url.pathname + url.search);
    }
    return () => { window.removeEventListener("popstate", update); window.removeEventListener('rdp:navigate', update); };
  }, []);
  return <DeviceProvider>{visitor ? <VisitorPage key={path} /> : <StaffGate><AdminApp /></StaffGate>}</DeviceProvider>;
}
