/* Every background role and the model it runs on now, with why. A role left empty is chosen by price on
 * the host (daedalus/host/helper_models.py); a model chosen for the operator that nothing on the page named
 * is what spent real money once, so each row says which model it came to and on whose word. */
import { type BackgroundRole, type Settings } from "../api";
import { t } from "../i18n";
import { NumRow, Row, SetGroup } from "../settingsrow";

type Props = { s: Settings; save: (patch: Partial<Settings>) => void; presetLabel: (id: string) => string };

const DEFAULT_BOUND = 2;

function price(role: BackgroundRole): string {
  // A plan is weighed at the API price published for its model: it bills no money but spends a quota.
  if (role.billing === "subscription") return role.usd_per_mtok !== null ? t("settings.background.billing.planPriced", { v: role.usd_per_mtok.toFixed(2) }) : t("settings.background.billing.plan");
  if (role.billing === "local") return t("settings.background.billing.local");
  if (role.billing === "metered" && role.usd_per_mtok !== null) return t("settings.background.billing.metered", { v: role.usd_per_mtok.toFixed(2) });
  return "";
}

export function BackgroundModels({ s, save, presetLabel }: Props) {
  const roles = s.background_roles ?? [];
  if (!roles.length) return null;
  const bound = s.assist?.auto_usd_per_mtok ?? DEFAULT_BOUND;
  return (
    <SetGroup title={t("settings.background.title")} help={t("settings.background.sub")} data-card="background-models">
      {roles.map((role) => {
        const cost = role.preset ? price(role) : "";
        const before = role.before && role.before !== role.preset ? t("settings.background.before", { model: presetLabel(role.before) }) : "";
        const why = t(`settings.background.why.${role.chosen_by}`, { v: bound.toFixed(2) });
        return (
          <Row key={role.id} title={t(`settings.background.role.${role.id}`)} desc={[why, cost, before].filter(Boolean).join(" · ")}
            data-background-role={role.id} data-chosen-by={role.chosen_by}>
            <span className="settings-row-value" data-preset={role.preset}>{role.preset ? presetLabel(role.preset) : t(role.chosen_by === "chat" ? "settings.background.chat" : role.chosen_by === "off" ? "common.off" : "settings.background.nothing")}</span>
          </Row>
        );
      })}
      <NumRow id="background-bound" setting="assist.auto_usd_per_mtok" title={t("settings.background.bound")} desc={t("settings.background.bound.sub")} unit="$"
        value={bound} min={0} step={0.1} onSave={(auto_usd_per_mtok) => save({ assist: { predict: true, ...s.assist, auto_usd_per_mtok } })} />
    </SetGroup>
  );
}
