import "server-only";
import { DataUnavailable } from "@/lib/data";

/** Asks resume_extractor to erase a CV: the message the site sends (pyfac/lib/resumes/azure-storage.ts), base64 JSON
 * that never expires. Needs "Storage Queue Data Message Sender" on resume-submissions for the admin app's identity. */
export async function queueErase(jobId: string): Promise<void> {
  const account = process.env.AZURE_STORAGE_ACCOUNT;
  if (!account) throw new DataUnavailable("AZURE_STORAGE_ACCOUNT is not set");
  const [{ QueueClient }, { DefaultAzureCredential }] = await Promise.all([
    import("@azure/storage-queue"),
    import("@azure/identity"),
  ]);
  const queue = new QueueClient(
    `https://${account}.queue.core.windows.net/resume-submissions`,
    new DefaultAzureCredential(),
  );
  const text = Buffer.from(JSON.stringify({ v: 1, type: "erase", job_id: jobId, source: "pyfac-site" })).toString(
    "base64",
  );
  try {
    await queue.sendMessage(text, { messageTimeToLive: -1 });
  } catch (err) {
    const status = (err as { statusCode?: number }).statusCode;
    throw new DataUnavailable(
      status === 403
        ? "the admin app may not send to the queue yet (it needs the Queue Message Sender role)"
        : `the queue did not take the erase (${status ?? (err as Error).message})`,
    );
  }
}
