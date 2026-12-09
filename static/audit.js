import { element, formatMoney, rowTime, statusLabel } from "./ui.js";

export function renderAuditEvent(event) {
  const { payload, event_type: type } = event;
  const labels = {
    RISK_DECISION: "Risk decision recorded",
    EXPLANATION: "Explanation recorded",
    ACTIVITY_REVIEWED: "Reviewer decision recorded",
    TRANSFER: "Payment posted",
    TRADE: "Paper trade posted",
    DEPOSIT: "Practice funds added",
    INVESTIGATION_SUMMARY: "Investigation summary recorded",
    DISPUTE_OPENED: "Dispute opened",
    DISPUTE_UPDATED: "Dispute status updated",
  };
  const descriptions = {
    RISK_DECISION: () => `${payload.action} · Risk score ${payload.score.toFixed(3)}`,
    EXPLANATION: () => payload.analyst_summary,
    ACTIVITY_REVIEWED: () => payload.status === "COMPLETED" ? "Approved" : "Declined",
    TRANSFER: () => formatMoney(payload.amount_paise),
    TRADE: () => `${payload.side} ${payload.quantity} ${payload.symbol} · ${formatMoney(payload.amount_paise)}`,
    DEPOSIT: () => formatMoney(payload.amount_paise),
    INVESTIGATION_SUMMARY: () => payload.summary,
    DISPUTE_OPENED: () => payload.dispute_id,
    DISPUTE_UPDATED: () => statusLabel(payload.status),
  };
  const node = element("li", null, "list-item");
  const time = element("time", rowTime(event.ts));
  time.dateTime = event.ts;
  node.append(element("h3", `#${event.seq} · ${labels[type] || statusLabel(type)}`), time);
  const description = descriptions[type]?.();
  if (description) node.append(element("p", description));
  const details = element("details");
  details.append(element("summary", "Entry hash"), element("code", event.entry_hash));
  node.append(details);
  return node;
}
