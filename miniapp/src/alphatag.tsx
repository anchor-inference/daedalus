// The mark Atlas carries while it is in alpha: beside the mode's name wherever a person enters it, and
// over its settings. It borrows the launcher's beta tag rather than a look of its own, so the app has
// one way to say "not settled yet", and it says it quietly: a person deciding whether to keep their
// notes in Atlas should see it, nobody else should have to read past it.

import { t } from "./i18n";

/** The small "Alpha" label; its title says what alpha means here. */
export function AlphaTag() {
  return <span className="beta-tag alpha-tag" data-alpha="" title={t("atlas.alpha.title")}>{t("atlas.alpha")}</span>;
}

/** The one line at the top of Atlas's settings that says what the label means. */
export function AlphaNote() {
  return <p className="set-hint atlas-alpha-note" data-alpha-note=""><AlphaTag /> {t("atlas.alpha.note")}</p>;
}
