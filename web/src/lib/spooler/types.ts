// The parts of Spooler's payloads this frontend reads. Spooler sends more;
// see PrinterConnection.to_dict() in printers/base.py for the full shape.

export type TraySpool = {
	tray_id: number;
	spool_id: number | null;
	name: string | null;
	vendor: string | null;
	material: string | null;
	color_hex: string | null;
	remaining_g: number | null;
	total_g: number | null;
	remaining_pct: number | null;
	link_status: string;
};

export type CanvasTray = {
	id: number;
	status: number | null; // 0 empty, 1 loaded, 2 active
	material: string | null;
	name: string | null;
	brand: string | null;
	color: string | null;
};

export type Printer = {
	id: string;
	name: string;
	printer_type: string;
	connected: boolean;
	// Why the printer is unreachable (printers/base.py) and when the outage began.
	offline_reason?: string | null;
	offline_since?: number | null;
	state: string;
	// Why a print paused, stopped or failed (printers/base.py), and a fault outside a print.
	state_reason?: Reason | null;
	standalone_fault?: Omit<Reason, 'kind' | 'initiated_by'> | null;
	phase?: string;
	last_seen?: number | null;
	firmware_tested?: boolean | null;
	ip?: string;
	auto_light?: boolean;
	has_access_code?: boolean;
	filament_mm?: number;
	gcode_layers?: number | null;
	// Obico failure detection (spaghetti.py) and the picture collection (dataset.py).
	spaghetti?: { state: 'ok' | 'suspect' | 'alert' | 'unavailable'; at: number; bad?: number; frames?: number } | null;
	dataset?: { pictures: number } | null;
	// The printer's raw status. The card reads the light and the speed from it.
	status: {
		LightStatus?: { SecondLight?: number };
		SpeedFactor?: number;
		// The CC2's move speed in mm/s (gcode_move.speed), when the frame carries it.
		PrintSpeed?: number | null;
		PrintInfo?: { PrintSpeedPct?: number };
		FanSpeed?: Record<string, number>;
		// The raw Canvas report: the print dialog needs canvas_id per tray for slot_map.
		canvas_info?: {
			canvas_list?: {
				canvas_id?: number;
				connected?: number;
				tray_list?: { tray_id: number; status?: number; filament_type?: string; filament_color?: string; brand?: string; filament_name?: string }[];
			}[];
		};
	};
	supports_upload?: boolean;
	upload_unsupported_reason?: string | null;
	// Advanced control (control.py): what this printer can do, and its limits.
	capabilities?: string[];
	control_available?: boolean;
	limits?: Record<string, { max?: number; assumed?: boolean; idle_only?: boolean }>;
	controls_verified?: boolean;
	supports_light?: boolean;
	firmware_version: string | null;
	attrs: { MachineName?: string; Model?: string; Name?: string; BrandName?: string };
	camera_url: string | null;
	camera_connected: boolean | null;
	filename: string;
	progress: number | null;
	layer: number;
	total_layer: number;
	time_remaining: number;
	time_elapsed: number;
	server_time: number;
	filament_g: number;
	filament_planned_g: number | null;
	// True when filament_g/filament_mm are the slicer's estimate (no extrusion counter on the printer).
	filament_estimated?: boolean;
	// pct: the slicer's time position of the pause (0–100), when its M73 lines give one.
	/** "Too little filament: …" while a print that started short runs (#141). */
	filament_notice?: string | null;
	/** What the loaded spools have left now, during a print (#148): {spool id: grams}; null when
	 *  no print runs or nothing is known. */
	spool_estimates?: Record<string, number> | null;
	gcode_pauses: { layer: number; z?: number | string | null; pct?: number | null }[];
	/** The time left from the file's own time map at the measured pace (#158); null without one. */
	eta?: { remaining_s: number; pace: number; pause_in_s: Record<string, number> } | null;
	/** How long this printer takes to get ready before its own clock starts, learned from its
	 *  recent completed prints (null until a kind has a few); while it gets ready, what is left
	 *  of that and the time to the finish (#315). null before the server has looked. */
	warmup?: {
		levelled: number | null;
		plain: number | null;
		any: number | null;
		/** How far this printer's prints usually run over the slicer's estimate, in % (#308). */
		overrun_pct?: number | null;
		left_s: number | null;
		finish_in_s: number | null;
	} | null;
	/** A print planned to start later on this printer (#313). */
	planned?: { start_at: number; finish_at: number | null; filename: string } | null;
	nozzle_temp: number;
	nozzle_target: number;
	bed_temp: number;
	bed_target: number;
	chamber_temp: number;
	chamber_target: number;
	tray_slots: number;
	canvas: { active_tray: number; trays: CanvasTray[] } | null;
	tray_spools: TraySpool[];
	// Slots Canvas auto-link asks about, with the spools to pick from ({"tray id": [spool ids]}).
	tray_choices?: Record<string, number[]>;
};

// A Spoolman spool, as /api/spoolman/api/v1/spool returns it.
export type Spool = {
	id: number;
	location?: string | null;
	remaining_weight?: number | null;
	initial_weight?: number | null;
	archived?: boolean;
	filament: {
		name?: string | null;
		material?: string | null;
		color_hex?: string | null;
		weight?: number | null;
		vendor?: { name?: string | null } | null;
	};
};

// A queue job as /api/queue sends it (job_queue.py).
export type QueueStatus = 'queued' | 'assigned' | 'printing' | 'done' | 'error' | 'stopped' | 'cancelled';
export type QueueTool = { t?: number; color?: string; name?: string; g?: number | null };
export type QueueJob = {
	id: string;
	status: QueueStatus | string;
	inbox?: boolean;
	// A waiting job: a free printer it can start on now instead of the job ready there.
	ready_on?: string | null;
	source?: 'upload' | 'printer_file' | string;
	filename?: string;
	added_at?: string;
	owner?: string | null;
	via?: string | null;
	printer_type?: string | null;
	printer_id?: string | null;
	assigned_printer_id?: string | null;
	material?: string | null;
	colour?: string | null;
	quantity?: number;
	priority?: number;
	due?: number | null;
	/** Earliest time the queue may hand this job to a printer (#327). */
	not_before?: number | null;
	/** Time it should be finished by (#327); the queue holds it until the latest start. */
	finish_by?: number | null;
	project?: string | null;
	reference?: string | null;
	note?: string | null;
	result?: 'ok' | 'failed' | null;
	error?: string | null;
	filament_warning?: string | null;
	thumbnail?: boolean | string | null;
	history_id?: string | null;
	print_id?: string | null;
	run_of?: string | null;
	gcode_filament_type?: string | null;
	print_info?: {
		print_time?: number | null;
		filament_g?: number | null;
		filament_m?: number | null;
		layers?: number | null;
		layer_height?: number | null;
		color_map?: QueueTool[];
	};
};

// A print request (print_requests.py), as /api/requests sends it.
export type PrintRequest = {
	id: string;
	title: string;
	stage: 'new' | 'approved' | 'queued' | 'printing' | 'done' | 'declined' | string;
	created_at: string;
	owner?: string | null;
	name?: string;
	email?: string;
	link?: string;
	note?: string;
	colour?: string;
	material?: string;
	quantity?: number;
	needed_by?: number | null;
	files?: { name: string; size?: number }[];
	reply?: string;
	problem?: string;
	notify?: boolean;
	job_id?: string | null;
	job?: { id: string; filename?: string; status: string; printer_id?: string | null } | null;
	estimate?: { start: number | null; end: number | null } | null;
};

// A webhook or power button (buttons.py), as this user may see it.
export type SpoolerButton = {
	id: string;
	label: string;
	kind?: 'webhook' | 'power';
	placement: string | null; // a printer id, or null for the menu
	confirm?: boolean;
	state?: 'on' | 'off' | null;
	auto_off_state?: 'armed' | 'cooling' | 'switching_off' | null;
	// What an admin (settings.manage) also gets, to edit the button.
	when?: 'any' | 'idle';
	url?: string | null;
	method?: 'GET' | 'POST' | null;
	body?: string | null;
	token?: string | null;
	vendor?: 'custom' | 'home_assistant' | 'shelly_gen2' | 'shelly_gen1';
	base_url?: string | null;
	target?: string | null;
	username?: string | null;
	password?: string | null;
	auto_off?: boolean;
	auto_off_delay_min?: number | null;
};

// Answers to Detect, Load switches and Test on the button settings page.
export type PowerMessage = { type: 'power_vendor' | 'power_targets' | 'power_test'; error?: string; vendor?: string; base_url?: string; targets?: { id: string; name: string }[]; state?: string };

export type Feature = { key: string; enabled: boolean };

// A file on a printer (file_list), with what the printer or the file says about it.
export type PrinterFile = {
	name?: string;
	path: string;
	size?: number;
	is_dir?: boolean;
	print_time?: number;
	layers?: number;
	filament_g?: number;
	filament_mm?: number;
	color_map?: { t: number; color?: string; name?: string }[];
};

export type FileInfo = {
	printer_id: string;
	filename: string;
	thumbnail_b64?: string;
	print_time?: number;
	layers?: number;
	filament_g?: number;
	color_map?: PrinterFile['color_map'];
};

export type Reason = {
	kind?: 'pause' | 'stop' | 'error';
	initiated_by?: 'spooler' | 'printer' | 'gcode' | 'unknown';
	category?: string;
	message?: string;
	action?: string;
	code?: string | number;
};
