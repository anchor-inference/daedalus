// The chip over a chat's composer while an artifact is open beside it: what the next message will
// tell the agent the operator is looking at ("Context: Checkout · 2 elements"). A press leaves it off
// that one message; a second press puts it back before it goes.

import { Icon } from "../icons";
import { plural, t } from "../i18n";
import { dropContext, useContextChip } from "./viewcontext";
import "./artifacts.css";

export function ContextChip({ sessionId }: { sessionId: string }) {
  const chip = useContextChip(sessionId);
  if (!chip) return null;
  const { summary, dropped } = chip;
  const what = summary.count > 0 ? `${summary.title} · ${plural("artifacts.context.elements", summary.count)}` : summary.title;
  const words = t("artifacts.context.label", { what });
  return (
    <button
      type="button"
      className={`chip af-context-chip ${dropped ? "dropped" : ""}`}
      data-context={dropped ? "dropped" : "on"}
      aria-pressed={!dropped}
      aria-label={dropped ? t("artifacts.context.add", { what: words }) : t("artifacts.context.drop", { what: words })}
      title={dropped ? t("artifacts.context.dropped") : t("artifacts.context.hint")}
      onClick={() => dropContext(sessionId, !dropped)}
    >
      <Icon name="shapes" size={12} />
      <span className="af-context-words">{words}</span>
      <Icon name={dropped ? "plus" : "close"} size={10} />
    </button>
  );
}
