import { t } from "../translations";

export function probColor(p) {
  return p >= 0.7 ? "var(--red)" : p >= 0.4 ? "var(--amber)" : "var(--sage)";
}

export const NAV = (lang, icons) => [
  { id: "home",       icon: icons.Home,       label: t("nav_home", lang) },
  { id: "symptoms",   icon: icons.Stethoscope,label: t("nav_symptoms", lang) },
  { id: "scan",       icon: icons.Camera,     label: t("nav_scan", lang) },
  { id: "reminders",  icon: icons.Bell,       label: t("nav_reminders", lang) },
  { id: "locator",    icon: icons.MapPin,     label: t("nav_locate", lang) },
  { id: "pharmacist", icon: icons.ShieldPlus, label: t("nav_portal", lang) },
];
