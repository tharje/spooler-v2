// What the queue page keeps while the app is open, as the previous interface kept it
// in module variables: the filters and whether Add to queue is folded out.
// (List or board is kept on the device, in localStorage.)
class QueueUi {
	project = $state<string | null>(null);
	material = $state('');
	printerId = $state('');
	addOpen = $state(false);
}

export const queueUi = new QueueUi();
