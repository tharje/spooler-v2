// Dragging cards on the queue board, for mouse and touch alike, as the pointer
// code in the previous interface: a mouse drags once it has moved a few pixels, a
// finger after holding the card for a moment, so the page still scrolls.
// A card has data-drag and data-job; a drop zone has data-drop (and
// data-printer for a printer's lane). Buttons and fields in a card never drag.

export type Drop = { job: string; zone: string; before: string | null; printer: string | undefined };

const HOLD_MS = 350;
const MOVE_PX = 6;

/** The job a card dropped at this height lands before, in a column. */
function dropBefore(col: Element, y: number, dragId: string): string | null {
	const cards = [...col.querySelectorAll<HTMLElement>('[data-job]')].filter((c) => c.dataset.job !== dragId);
	const next = cards.find((c) => {
		const r = c.getBoundingClientRect();
		return y < r.top + r.height / 2;
	});
	return next?.dataset.job ?? null;
}

/** Svelte action on the board: calls ondrop when a card is let go over a zone. */
export function boardDrag(node: HTMLElement, ondrop: (d: Drop) => void) {
	type State = { card: HTMLElement; id: string; x: number; y: number; on: boolean; pointer: number; timer?: ReturnType<typeof setTimeout>; ghost?: HTMLElement; dx?: number; dy?: number; zone?: HTMLElement | null };
	let drag: State | null = null;
	let cb = ondrop;
	// A drag ends with a click on what was dragged; that click must not open anything.
	let justDragged = false;
	const swallow = (ev: MouseEvent) => {
		if (!justDragged) return;
		justDragged = false;
		ev.stopPropagation();
		ev.preventDefault();
	};

	function begin() {
		if (!drag || drag.on) return;
		drag.on = true;
		const r = drag.card.getBoundingClientRect();
		const ghost = drag.card.cloneNode(true) as HTMLElement;
		ghost.classList.add('drag-ghost');
		ghost.style.setProperty('--w', `${r.width}px`);
		document.body.appendChild(ghost);
		drag.ghost = ghost;
		drag.dx = drag.x - r.left;
		drag.dy = drag.y - r.top;
		drag.card.classList.add('opacity-35');
		moveTo(drag.x, drag.y);
		navigator.vibrate?.(15);
	}
	function moveTo(x: number, y: number) {
		if (!drag?.ghost) return;
		drag.ghost.style.setProperty('--x', `${x - (drag.dx ?? 0)}px`);
		drag.ghost.style.setProperty('--y', `${y - (drag.dy ?? 0)}px`);
		node.querySelectorAll('.is-drop').forEach((e) => e.classList.remove('is-drop'));
		const under = document.elementFromPoint(x, y);
		const zone = (under?.closest('[data-drop="printer"]') ?? under?.closest('[data-drop]')) as HTMLElement | null;
		if (zone && node.contains(zone)) zone.classList.add('is-drop');
		drag.zone = zone && node.contains(zone) ? zone : null;
	}
	function down(ev: PointerEvent) {
		const card = (ev.target as Element).closest<HTMLElement>('[data-drag]');
		if (!card || ev.button > 0 || (ev.target as Element).closest('button, input, textarea, select, a, [role=combobox]')) return;
		drag = { card, id: card.dataset.job ?? '', x: ev.clientX, y: ev.clientY, on: false, pointer: ev.pointerId, timer: ev.pointerType === 'touch' ? setTimeout(begin, HOLD_MS) : undefined };
	}
	function move(ev: PointerEvent) {
		if (!drag || ev.pointerId !== drag.pointer) return;
		if (!drag.on) {
			const far = Math.hypot(ev.clientX - drag.x, ev.clientY - drag.y) > MOVE_PX;
			if (far && drag.timer) {
				clearTimeout(drag.timer); // a finger scrolling
				drag = null;
				return;
			}
			if (far) begin();
			else return;
		}
		moveTo(ev.clientX, ev.clientY);
	}
	function up(ev: PointerEvent) {
		if (!drag) return;
		clearTimeout(drag.timer);
		const d = drag;
		drag = null;
		if (!d.on) return;
		justDragged = true;
		setTimeout(() => (justDragged = false), 0);
		d.ghost?.remove();
		d.card.classList.remove('opacity-35');
		node.querySelectorAll('.is-drop').forEach((e) => e.classList.remove('is-drop'));
		if (!d.zone) return;
		const zone = d.zone.dataset.drop ?? '';
		cb({ job: d.id, zone, before: zone === 'waiting' ? dropBefore(d.zone, ev.clientY, d.id) : null, printer: d.zone.dataset.printer });
	}
	// While a finger drags, the page must not scroll under it.
	const touchmove = (ev: TouchEvent) => drag?.on && ev.preventDefault();
	// The browser's own drag of a card's picture would cancel ours.
	const dragstart = (ev: DragEvent) => (ev.target as Element).closest?.('[data-drag]') && ev.preventDefault();

	node.addEventListener('pointerdown', down);
	node.addEventListener('click', swallow, true);
	node.addEventListener('dragstart', dragstart);
	document.addEventListener('pointermove', move);
	document.addEventListener('pointerup', up);
	document.addEventListener('pointercancel', up);
	document.addEventListener('touchmove', touchmove, { passive: false });
	return {
		update(next: (d: Drop) => void) {
			cb = next;
		},
		destroy() {
			node.removeEventListener('pointerdown', down);
			node.removeEventListener('click', swallow, true);
			node.removeEventListener('dragstart', dragstart);
			document.removeEventListener('pointermove', move);
			document.removeEventListener('pointerup', up);
			document.removeEventListener('pointercancel', up);
			document.removeEventListener('touchmove', touchmove);
		}
	};
}
