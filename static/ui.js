const byId = (id) => document.getElementById(id);
const money = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
const formatMoney = (paise) => money.format(paise / 100);
const statusLabel = (value) => value.toLowerCase().replaceAll("_", " ");

function feedback(message = "", error = false) {
  const box = byId("feedback");
  box.textContent = message;
  box.hidden = !message;
  box.dataset.error = error;
}

function action(button, run) {
  button.addEventListener("click", async () => {
    button.disabled = true;
    feedback();
    try {
      await run();
    } catch (error) {
      feedback(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, run, className = "secondary") {
  const node = element("button", label, className);
  node.type = "button";
  action(node, run);
  return node;
}

function stateBadge(state) {
  const badge = element("span", statusLabel(state), "state");
  badge.dataset.state = state;
  return badge;
}

function item(title, state) {
  const node = element("div", null, "list-item");
  const heading = element("div", null, "item-heading");
  heading.append(element("h3", title));
  if (state) heading.append(stateBadge(state));
  node.append(heading);
  return node;
}

function renderList(id, values, empty, render) {
  byId(id).replaceChildren(...(values.length ? values.map(render) : [element("p", empty)]));
}

function rowTime(value) {
  return new Date(value).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" });
}

export { byId, formatMoney, statusLabel, feedback, action, element, button, stateBadge, item, renderList, rowTime };
