// One confirmation dialog for the whole page (ConfirmHost.svelte shows it).
// Use it instead of window.confirm: `if (await ask({ ... })) doIt()`.

type Ask = { title: string; description?: string; action?: string; destructive?: boolean };

class Confirm {
	current = $state<(Ask & { resolve: (ok: boolean) => void }) | null>(null);

	ask(q: Ask): Promise<boolean> {
		this.current?.resolve(false);
		return new Promise((resolve) => (this.current = { ...q, resolve }));
	}

	answer(ok: boolean) {
		this.current?.resolve(ok);
		this.current = null;
	}
}

export const confirmer = new Confirm();
export const ask = (q: Ask) => confirmer.ask(q);
