import "server-only";

// Everything this site shows comes from pyfac-retrieval (resume_extractor/retrieval), which decides who may sign in and
// what each one sees: a recruiter, their sponsor's students; an admin, everyone. The site holds no data and no
// database login; it names the signed-in Google email on each request (X-Recruiter-Email), with its own secret.
//   RETRIEVAL_URL     its internal address
//   RECRUIT_SECRET    its RECRUIT_SECRET

export type Me = { email: string; admin: boolean; sponsor: { id: number; name: string } | null };

export type Card = {
  job_id: string;
  name: string;
  email: string | null;
  headline: string | null;
  /** The extractor's profile summary: who they are and their strongest skills (≤ 60 words). */
  summary: string | null;
  academic_status: string | null;
  /** The year of the degree being studied, from the CV (written, or counted from its start date); null if unknown. */
  study_year: number | null;
  school: string | null;
  school_name: string | null;
  city: string | null;
  skills: string[];
  languages: { language: string | null; cefr: string | null; proficiency: string | null }[];
  experiences: number;
  projects: number;
  updated_at: string;
  /** With a search that asks for skills: this student's skills that are among them (by concept or name), first in
   * `skills` and set in the accent. */
  asked_skills?: string[];
  /** With a search that asks for skills: what the student has of each, and where their CV shows it. */
  match?: Match;
};

/** A CV entry that names a skill: the student page's n-th job, project or activity. */
export type Evidence = {
  kind: "job" | "project" | "activity";
  index: number;
  title: string;
  start: string | null;
  end: string | null;
  current: boolean;
};

/** One skill a search asks for, for one student: had (`as`: under another of its names), near (`as`: the skill near
 * it), related (not listed, but their CV is close to it in meaning), or missing. Never a score. */
export type SkillMatch = {
  skill: string;
  level: "must" | "nice";
  state: "has" | "near" | "related" | "missing";
  as?: string;
  /** Had only because a certificate of theirs attests it: that certificate's name. */
  via?: string;
  years?: number | null;
  last_used?: string | null;
  evidence?: Evidence[];
};

/** One spoken language a search asks for, for one student: spoken at the level asked or over, below it, listed with no
 * level, or missing; `as`: their level as the CV gives it (a CEFR level, or a word: "fluent"). Never a score. */
export type LanguageMatch = {
  language: string;
  label: string;
  level: "must" | "nice";
  state: "has" | "below" | "unstated" | "missing";
  as?: string | null;
};

/** One certificate a search asks for, for one student: held (one it names), near (a course of it: "CCNA 1" for CCNA),
 * or missing; `as`: theirs as their CV writes it, with its date and verification link. Never a score. */
export type CertificateMatch = {
  certificate: string;
  level: "must" | "nice";
  state: "has" | "near" | "missing";
  as?: string;
  issue_date?: string;
  credential_url?: string;
};

export type Match = {
  skills: SkillMatch[];
  must: number;
  must_had: number;
  nice: number;
  nice_had: number;
  languages?: LanguageMatch[];
  certificates?: CertificateMatch[];
};

/** A certificate a search asks for ("AWS", "CCNA"); `certificate`: the one it names, when exactly one. */
export type Certified = { name: string; sent: string; required: boolean; certificate: string | null };

/** A spoken language a search asks for. `sent`: how the page sends it back with an edited reading. */
export type Spoken = {
  label: string;
  sent: string;
  language: string;
  code: string | null;
  cefr: string | null;
  proficiency: string | null;
  required: boolean;
};

/** How a search was read (by the model, or as the recruiter edited it), sent back with the next search for the same
 * words (`q`). Statuses and schools are not in it: they are the sidebar's ticks. */
export type Reading = {
  q: string;
  source: string;
  must: string[];
  nice: string[];
  stressed: string[];
  topics: string[];
  places: string[];
  names: string[];
  /** Roles hired for ("developer"): matched by meaning against the students' jobs, projects and summaries. */
  roles: string[];
  /** Spoken languages asked, with the level: they rank, never filter. */
  languages?: Spoken[];
  /** Certificates asked: they rank, never filter. */
  certifications?: Certified[];
  /** Must-haves nobody lists as a skill: searched as topics instead. */
  dropped: string[];
  /** The words of the search each part was read from (an item of the lists above, or a status or school ticked). */
  said?: { item: string; words: string }[];
  /** Nobody has every must-have: those with the most come first. */
  relaxed: boolean;
  near_names: boolean;
};

/** A search's longest length (pyfac-retrieval's MAX_QUERY). */
export const MAX_QUERY = 600;

export type DomainNode = {
  id: string;
  label: string;
  count: number;
  children: { id: string; label: string; count: number }[];
};

export type Page = {
  students: Card[];
  count: number;
  pool: number;
  page: number;
  page_size: number;
  /** The skills the search asked for: set first and in the accent on each card. */
  highlight: string[];
  /** model, memory or database (read by the model), ontology (skill names, no model), edited, none (words as typed). */
  read: string;
  reading: Reading | null;
  /** The ticks in effect: the page's, and what the search said the students study and where. */
  filters: { status: string[]; school: string[]; year?: string[] };
  /** Relaxed searches: a must-have made a plus, and how many would then have all the others. */
  if_plus: { skill: string; count: number }[];
  /** How many of the students found have each skill asked (by its chip's name; a language: at the level asked), and
   * every must-have (null: none asked). */
  having?: Record<string, number>;
  with_all?: number | null;
  /** Nobody found: one filter fewer, and how many it would find. */
  without: {
    kind: "status" | "school" | "year" | "skill" | "domain" | "place" | "name" | "word";
    value: string | null;
    count: number;
    label?: string;
  }[];
  facets: {
    status: Record<string, number>;
    school: Record<string, number>;
    skill: Record<string, number>;
    /** Years of study ("3"), from the CVs. */
    year?: Record<string, number>;
    /** Domains cut from ESCO for this pool (retrieval/domains.py), most students first. */
    domain?: DomainNode[];
    /** Names of the ticked domains, for any the tree no longer shows. */
    domain_labels?: Record<string, string>;
  };
};

type Dated = { start_date?: string | null; end_date?: string | null; is_current?: boolean };

export type Detail = Card & {
  match?: Match;
  site: { github_url: string | null; linkedin_url: string | null };
  has_file: boolean;
  profile: {
    metadata: {
      headline?: string | null;
      summary?: string | null;
      contact?: {
        phone?: string | null;
        linkedin_url?: string | null;
        github_url?: string | null;
        portfolio_url?: string | null;
        other_links?: string[];
      };
    };
    experiences: (Dated & {
      company?: string | null;
      title?: string | null;
      responsibilities?: string[];
      achievements?: string[];
      technologies?: string[];
      location?: { raw?: string | null; city?: string | null } | null;
    })[];
    education: (Dated & {
      institution?: string | null;
      degree?: string | null;
      field_of_study?: string | null;
      grade?: string | null;
    })[];
    projects: (Dated & {
      name?: string | null;
      role?: string | null;
      description?: string | null;
      technologies?: string[];
      url?: string | null;
    })[];
    certifications: {
      name: string;
      issuer?: string | null;
      issue_date?: string | null;
      credential_id?: string | null;
      credential_url?: string | null;
      /** The catalogue's certificate this one is, whatever its spelling. */
      known?: { name: string; short: string | null; issuer: string; kind: "exam" | "course" | "language" | "licence" };
    }[];
    activities: (Dated & {
      kind: string;
      name?: string | null;
      organization?: string | null;
      role?: string | null;
      description?: string | null;
    })[];
    languages: { language: string; cefr?: string | null; proficiency?: string | null; raw?: string | null }[];
    interests: string[];
    summaries: { experience?: string; activity?: string; profile?: string };
    skills: {
      name: string;
      kind: string;
      explicit: boolean;
      years_estimated: number | null;
      last_used: string | null;
      aliases?: string[];
    }[];
  };
};

export class Unavailable extends Error {}

/** A request to the retrieval service as `email`. Null when it says no (403, 404); throws when it can't answer. */
export async function call(
  path: string,
  email: string,
  init: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<Response | null> {
  const base = process.env.RETRIEVAL_URL;
  const secret = process.env.RECRUIT_SECRET;
  if (!base || !secret) throw new Unavailable("RETRIEVAL_URL or RECRUIT_SECRET is not set");
  let res: Response;
  try {
    res = await fetch(new URL(path, base), {
      cache: "no-store",
      signal: init.signal ?? AbortSignal.timeout(init.timeoutMs ?? 20_000),
      headers: { Authorization: `Bearer ${secret}`, "X-Recruiter-Email": email },
    });
  } catch (err) {
    throw new Unavailable(`retrieval unreachable: ${(err as Error).message}`);
  }
  if (res.status === 403 || res.status === 404) return null;
  if (!res.ok && res.status !== 429 && res.status !== 410) throw new Unavailable(`retrieval answered ${res.status}`);
  return res;
}

/** At sign-in, `hd` is Google's hosted domain (a Workspace account's): with it, a sponsor's allowed email domain may add
 * them as a recruiter first. */
export async function me(email: string, signin = false, hd = ""): Promise<Me | null> {
  const query = signin ? `?${new URLSearchParams({ signin: "1", hd })}` : "";
  const res = await call(`/internal/recruit/me${query}`, email);
  return res ? ((await res.json()) as Me) : null;
}

export async function students(email: string, params: URLSearchParams): Promise<Page> {
  const res = await call(`/internal/recruit/students?${params}`, email);
  if (!res) throw new Unavailable("no access");
  return (await res.json()) as Page;
}

/** The skills of the search a student was opened from (the student page's must and nice). */
export type Ask = { must: string[]; nice: string[]; cert?: string[]; certNice?: string[] };

const askParams = (ask: Ask) => {
  const params = new URLSearchParams();
  for (const k of ask.must) params.append("must", k);
  for (const k of ask.nice) params.append("nice", k);
  for (const k of ask.cert ?? []) params.append("cert", k);
  for (const k of ask.certNice ?? []) params.append("cert_nice", k);
  return params;
};

export async function student(
  email: string,
  jobId: string,
  ask: Ask = { must: [], nice: [] },
): Promise<Detail | "limited" | null> {
  const query = askParams(ask).toString();
  const res = await call(`/internal/recruit/students/${encodeURIComponent(jobId)}${query ? `?${query}` : ""}`, email);
  if (!res) return null;
  if (res.status === 429) return "limited";
  return (await res.json()) as Detail;
}

/** Skills of the pool starting with what is typed, most students first. */
export async function skillSuggestions(email: string, prefix: string): Promise<string[]> {
  const res = await call(`/internal/recruit/skills?prefix=${encodeURIComponent(prefix.slice(0, 60))}`, email, {
    timeoutMs: 5_000,
  });
  return res ? ((await res.json()) as { skills: string[] }).skills : [];
}

// ── offers: job postings and PFE books (pyfac-retrieval /internal/recruit/offers) ──

export type Requirement = { skill: string; level: "must" | "nice"; quote: string; concept_uri: string | null };

export type Offer = {
  id: string;
  position: number;
  ref: string | null;
  title: string;
  organization: string | null;
  role: string | null;
  contract: string | null;
  places: number | null;
  duration: string | null;
  location: string | null;
  remote: boolean | null;
  statuses: string[] | null;
  years_min: number | null;
  summary: string | null;
  topics: string[] | null;
  requirements: Requirement[];
  either_or: { skills: string[]; quote: string }[];
  languages: { value: string; quote: string }[];
  fields_of_study: { value: string; quote: string }[];
  dropped: number;
  edited: boolean;
  /** What matching uses: the recruiter's corrections where they made some, else the reading. */
  wants: { must: string[]; nice: string[]; topics: string[] };
};

export type Book = {
  id: string;
  filename: string;
  uploaded_by: string;
  created_at: string;
  /** The orchestrator's job: queued and running while it is read, then completed or failed. */
  status: "queued" | "running" | "completed" | "failed" | "cancelled" | "stalled";
  phase: string;
  error: string | null;
  /** Students see it on the PYFAC site's dashboard (once read); private: only the sponsor's recruiters and admins. */
  public: boolean;
  offers: Offer[];
};

export type OfferMatch = {
  offer: Offer;
  students: Card[];
  count: number;
  pool: number;
  page: number;
  page_size: number;
  /** The years of study kept (none: every year); `preset`: a PFE offer's 3rd year, not the recruiter's choice; counts
   * of each year among the students ranked; `unknown`: those whose CV gives none, listed after. */
  year?: { kept: string[]; preset: boolean; counts: Record<string, number>; unknown: number };
};

/** A request with a method and a body; the answer as is (the caller reads its status). */
export async function send(
  path: string,
  email: string,
  init: { method: string; body?: BodyInit; json?: unknown },
): Promise<Response> {
  const base = process.env.RETRIEVAL_URL;
  const secret = process.env.RECRUIT_SECRET;
  if (!base || !secret) throw new Unavailable("RETRIEVAL_URL or RECRUIT_SECRET is not set");
  const headers: Record<string, string> = { Authorization: `Bearer ${secret}`, "X-Recruiter-Email": email };
  if (init.json !== undefined) headers["Content-Type"] = "application/json";
  try {
    return await fetch(new URL(path, base), {
      method: init.method,
      cache: "no-store",
      signal: AbortSignal.timeout(150_000),
      headers,
      body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
    });
  } catch (err) {
    throw new Unavailable(`retrieval unreachable: ${(err as Error).message}`);
  }
}

export async function books(email: string): Promise<Book[]> {
  const res = await call("/internal/recruit/offers", email);
  if (!res) throw new Unavailable("no access");
  return ((await res.json()) as { books: Book[] }).books;
}

export async function matchOffer(
  email: string,
  offerId: string,
  page: number,
  years: string[] = [],
): Promise<OfferMatch | null> {
  const params = new URLSearchParams({ page: String(page) });
  for (const y of years) params.append("year", y);
  const res = await call(`/internal/recruit/offers/${encodeURIComponent(offerId)}/students?${params}`, email);
  return res ? ((await res.json()) as OfferMatch) : null;
}
