import { useEffect, useState } from "react";
import Analytics from "./economy/Analytics";
import Alerts from "./economy/Alerts";
import Cases from "./economy/Cases";
import Explorer from "./economy/Explorer";
import Integrity from "./economy/Integrity";
import Overview from "./economy/Overview";
import PlayerFinance from "./economy/PlayerFinance";
import { PageHeader } from "../components/ui";

const TABS = ["Overview", "Explorer", "Player", "Analytics", "Integrity", "Alerts", "Cases"] as const;
type Tab = typeof TABS[number];
const TAB_RU: Record<Tab, string> = {
  Overview: "Обзор", Explorer: "Проводник", Player: "Игрок",
  Analytics: "Аналитика", Integrity: "Целостность",
  Alerts: "Алерты", Cases: "Дела",
};

const ROUTE_TAB: Record<string, Tab> = {
  overview: "Overview", explorer: "Explorer", player: "Player",
  analytics: "Analytics", integrity: "Integrity", alerts: "Alerts",
  cases: "Cases",
};

export default function EconomyCenter({ route = [] }: { route?: string[] }) {
  const [tab, setTab] = useState<Tab>(
    ROUTE_TAB[(route[0] ?? "").toLowerCase()] ?? "Overview");
  const [playerUid, setPlayerUid] = useState<string | undefined>(undefined);
  const [caseId, setCaseId] = useState<number | undefined>(undefined);
  const [explorerInit, setExplorerInit] = useState<{
    user?: string; source?: string }>({});
  useEffect(() => {
    const key = (route[0] ?? "").toLowerCase();
    if (ROUTE_TAB[key]) setTab(ROUTE_TAB[key]);
    if (key === "player" && route[1]) setPlayerUid(route[1]);
    if (key === "cases" && route[1]) setCaseId(parseInt(route[1], 10) || undefined);
    if (key === "explorer" && route[1] && route[2]) {
      if (route[1] === "user") setExplorerInit({ user: route[2] });
      if (route[1] === "source")
        setExplorerInit({ source: decodeURIComponent(route[2]) });
    } else if (key !== "explorer") {
      setExplorerInit({});
    }
  }, [route.join("/")]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div>
      <PageHeader title="Центр экономики"
        subtitle="Журнал Economy Ledger, сверка, аналитика и расследования" />
      <div className="cc-tabs">
        {TABS.map(t => (
          <button key={t}
            className={`cc-tab ${tab === t ? "cc-tab-active" : ""}`}
            onClick={() => setTab(t)}>{TAB_RU[t]}</button>
        ))}
      </div>
      {tab === "Overview" && <Overview />}
      {tab === "Explorer" && (
        <Explorer key={JSON.stringify(explorerInit)}
          initialUser={explorerInit.user} initialSource={explorerInit.source} />)}
      {tab === "Player" && <PlayerFinance key={playerUid ?? "_"} initialUid={playerUid} />}
      {tab === "Analytics" && <Analytics />}
      {tab === "Integrity" && <Integrity />}
      {tab === "Alerts" && <Alerts />}
      {tab === "Cases" && <Cases key={caseId ?? "_"} initialId={caseId} />}
    </div>
  );
}
