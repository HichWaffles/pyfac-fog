// The profile card's choices, as on the site (pyfac/lib/profile/options.ts: keep the keys in sync). The admin app is
// built on its own, so it can't import the site's file.
export const ACADEMIC_STATUSES = [
  { key: "engineering_cycle", label: "Engineering cycle" },
  { key: "licence", label: "Licence (bachelor)" },
  { key: "master", label: "Master" },
  { key: "doctorate", label: "Doctorate or teaching staff" },
  { key: "graduate", label: "Graduate or professional" },
  { key: "other", label: "Other" },
];

export const ESTABLISHMENTS = [
  { key: "enis", label: "ENIS · Sfax" },
  { key: "isims", label: "ISIMS · Sfax" },
  { key: "fss", label: "FSS · Sfax" },
  { key: "iset-sfax", label: "ISET Sfax" },
  { key: "iit", label: "IIT · Sfax" },
  { key: "polytech-sfax", label: "Polytech Sfax" },
  { key: "insat", label: "INSAT · Tunis" },
  { key: "ensi", label: "ENSI · Manouba" },
  { key: "enit", label: "ENIT · Tunis" },
  { key: "isi", label: "ISI · Ariana" },
  { key: "supcom", label: "SUP'COM · Tunis" },
  { key: "fst", label: "FST · Tunis" },
  { key: "enicarthage", label: "ENICarthage" },
  { key: "esprit", label: "ESPRIT" },
  { key: "smu-medtech", label: "SMU / MedTech" },
  { key: "tek-up", label: "TEK-UP" },
  { key: "sesame", label: "SESAME University" },
  { key: "eniso", label: "ENISO · Sousse" },
  { key: "isitcom", label: "ISITCom · Hammam Sousse" },
  { key: "enim", label: "ENIM · Monastir" },
  { key: "fsm", label: "FSM · Monastir" },
  { key: "enib", label: "ENIB · Bizerte" },
  { key: "enig", label: "ENIG · Gabès" },
  { key: "partner-company", label: "Partner company / IT company" },
  { key: "other-company", label: "Other company / professional" },
  { key: "other", label: "Other school (typed in)" },
];

export const OTHER_ESTABLISHMENT = "other";
