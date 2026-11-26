// What anyone on the class network sees at http://<host>:7900/join: how to join. The host's address comes from the
// server (it fills the meta tag).
import { createRoot } from "react-dom/client";
import "../styles.css";
import { Panel, Shell, Title } from "../lib/ui";

const host = document.querySelector<HTMLMetaElement>('meta[name="class-host"]')?.content || "<host address>";
const invitesOnly = document.querySelector<HTMLMetaElement>('meta[name="invites-only"]')?.content === "1";

function Code({ children }: { children: string }) {
  return (
    <pre className="glass-soft overflow-x-auto rounded-xl px-4 py-3 font-mono text-sm text-blue-50">{children}</pre>
  );
}

function App() {
  return (
    <Shell area="Join">
      <Title meta="your laptop helps read CVs · pause or leave any time">Join the PYFAC fog</Title>
      <div className="grid max-w-3xl gap-6">
        <Panel title="1. Before">
          <p className="text-blue-100/80">
            Docker Desktop running, and the kit unzipped (the host serves it at{" "}
            <code className="text-blue-50">/kit.zip</code>), ideally prepared at home with{" "}
            <code className="text-blue-50">join -Prepare</code>.
          </p>
        </Panel>
        {invitesOnly ? (
          <Panel title="2. With your invite">
            <p className="mb-3 text-blue-100/80">
              This run joins by invite. The host hands you a file named after you: put it in the kit's folder and run,
              from there:
            </p>
            <Code>{`.\\join.ps1 -Invite .\\ali.invite`}</Code>
          </Panel>
        ) : (
          <Panel title="2. With the code on the host's screen">
            <p className="mb-2 text-sm text-blue-200/70">Windows (PowerShell), from the kit's folder:</p>
            <Code>{`.\\join.ps1 -Class ${host} -Code <code> -Name <your-name>`}</Code>
            <p className="mb-2 mt-4 text-sm text-blue-200/70">macOS, Linux:</p>
            <Code>{`./join.sh --class ${host} --code <code> --name <your-name>`}</Code>
          </Panel>
        )}
        <Panel title="3. Then">
          <p className="text-blue-100/80">
            It opens your laptop's own page when it's in (<code className="text-blue-50">http://127.0.0.1:7800</code>).
            Pause there, or with <code className="text-blue-50">.\fog.ps1 pause</code>. When the class is over:{" "}
            <code className="text-blue-50">.\fog.ps1 leave</code>.
          </p>
        </Panel>
      </div>
    </Shell>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
