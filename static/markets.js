import { byId, element, formatMoney } from "./ui.js";

const tabs = document.querySelectorAll("[data-market]");
const icons = { BTC: "₿", ETH: "♦", RELIANCE: "R", TCS: "T", INFY: "I" };
let filter = "all";
let loading = false;

function filterMarkets() {
  for (const tab of tabs) tab.setAttribute("aria-pressed", tab.dataset.market === filter);
  for (const row of byId("market-list").children) {
    row.hidden = filter !== "all" && row.dataset.type !== filter;
  }
}

for (const tab of tabs) {
  tab.addEventListener("click", () => {
    filter = tab.dataset.market;
    filterMarkets();
  });
}

export async function showMarkets(api) {
  if (loading) return;
  loading = true;
  const list = byId("market-list");
  const source = byId("market-source");
  source.textContent = "";
  try {
    const assets = await api("/market", { key: null });
    assets.sort((a, b) => a.market.localeCompare(b.market));
    list.replaceChildren();
    await Promise.all(assets.map(async ({ symbol, name, market }) => {
      const row = element("li");
      row.dataset.type = market;
      const icon = element("span", icons[symbol] || symbol[0], "coin");
      icon.dataset.symbol = symbol;
      icon.setAttribute("aria-hidden", "true");
      const price = element("strong", "…");
      row.append(icon, element("b", symbol), element("span", name, "asset-name"), price);
      list.append(row);
      row.hidden = filter !== "all" && market !== filter;
      const quote = await api('/market/' + encodeURIComponent(symbol), { key: null }).catch(() => null);
      price.textContent = quote?.price_paise == null ? "Unavailable" : formatMoney(quote.price_paise);
      price.title = [quote?.source, quote?.as_of].filter(Boolean).join(" · ");
      if (quote?.source === "Sample price") source.textContent = "Sample prices for practice trading";
    }));
    if (!source.textContent) source.textContent = "Practice quotes may be delayed";
  } catch {
    list.textContent = "Markets are unavailable right now.";
  } finally {
    loading = false;
  }
}
