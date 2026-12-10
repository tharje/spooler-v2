// The queue's API calls (job_queue.py through http_handler.py), as _queueCall()
// in the previous interface: a failed call becomes a toast, and the queue reloads.
import { toast } from 'svelte-sonner';
import { live } from './live.svelte';
import type { QueueJob } from './types';

export async function queueCall<T = Record<string, unknown>>(method: string, path: string, body?: unknown): Promise<T> {
	const r = await fetch(path, {
		method,
		headers: body ? { 'Content-Type': 'application/json' } : {},
		body: body ? JSON.stringify(body) : undefined
	});
	const d = await r.json().catch(() => ({}));
	if (!r.ok) throw new Error(d.error || 'Something went wrong');
	return d as T;
}

const jobPath = (id: string) => `/api/queue/${encodeURIComponent(id)}`;

/** Change a job, then reload the queue; a refusal from the server is a toast. */
export async function patchJob(id: string, changes: Record<string, unknown>): Promise<QueueJob | null> {
	try {
		const d = await queueCall<{ job?: QueueJob }>('PATCH', jobPath(id), changes);
		await live.loadQueue();
		return d.job ?? null;
	} catch (e) {
		toast.error((e as Error).message);
		return null;
	}
}

export async function removeJob(id: string) {
	try {
		await queueCall('DELETE', jobPath(id));
	} catch (e) {
		toast.error((e as Error).message);
	}
	await live.loadQueue();
}

export async function printAgain(id: string) {
	try {
		const d = await queueCall<{ job: QueueJob }>('POST', `${jobPath(id)}/again`);
		toast(`Queued again: ${d.job.filename}`);
	} catch (e) {
		toast.error((e as Error).message);
	}
	await live.loadQueue();
}

/** Start a waiting job on a printer, as dropping its card on the printer's lane
 *  does: tie it to that printer and put it first, so the printer takes it if it
 *  is free. Returns the job when it is ready there (the caller opens the start
 *  dialog; nothing starts until Print in it), else says the printer is busy. */
export async function startOn(job: QueueJob, printerId: string): Promise<QueueJob | null> {
	const path = jobPath(job.id);
	try {
		if (job.inbox) await queueCall('PATCH', path, { inbox: false }); // sorted by being started
		let ready = job;
		if (!(job.status === 'assigned' && job.assigned_printer_id === printerId)) {
			await queueCall('PATCH', path, { printer_id: printerId });
			ready = (await queueCall<{ job?: QueueJob }>('PATCH', path, { move_to: 0 })).job ?? job;
		}
		await live.loadQueue();
		if (ready.status === 'assigned' && ready.assigned_printer_id === printerId) return ready;
		toast(`${live.printers[printerId]?.name ?? printerId} is busy: ${job.filename} prints there next`);
	} catch (e) {
		toast.error((e as Error).message);
		live.loadQueue();
	}
	return null;
}
