import Shell from "@/components/Shell";
import OntologyGraph from "@/components/ontology/OntologyGraph";
import { requireAdmin } from "@/lib/auth";

export const dynamic = "force-dynamic";

/** The whole ontology, to look around in: ESCO, our IT vocabulary and what the model added (Skill links). */
export default async function Ontology() {
  const email = await requireAdmin();
  return (
    <Shell current="/ontology" email={email} wide>
      <h1 className="sr-only">Ontology</h1>
      <OntologyGraph />
    </Shell>
  );
}
