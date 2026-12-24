import { useState } from "react";
import CustomerChat from "./pages/CustomerChat";
import OpsDashboard from "./pages/OpsDashboard";

export default function App() {
  const params = new URLSearchParams(window.location.search);
  const initialTab = params.get("view") === "chat" || params.get("awb") ? "chat" : "ops";
  const [tab, setTab] = useState<"ops" | "chat">(initialTab);
  const [chatAwb, setChatAwb] = useState<string>(params.get("awb") || "");

  const openChatForAwb = (awb: string) => {
    setChatAwb(awb);
    setTab("chat");
  };

  return (
    <div>
      <header className="topbar">
        <div className="brand">
          <span className="brand-dot" />
          Dellivery NDR Rescue
        </div>
        <nav className="nav-tabs">
          <button
            className={`nav-btn ${tab === "ops" ? "active" : ""}`}
            onClick={() => setTab("ops")}
          >
            Operations Dashboard
          </button>
          <button
            className={`nav-btn ${tab === "chat" ? "active" : ""}`}
            onClick={() => setTab("chat")}
          >
            Customer Chat
          </button>
        </nav>
      </header>
      <main className="container">
        {tab === "ops" ? (
          <OpsDashboard onOpenCustomerChat={openChatForAwb} />
        ) : (
          <CustomerChat initialAwb={chatAwb} />
        )}
      </main>
    </div>
  );
}
