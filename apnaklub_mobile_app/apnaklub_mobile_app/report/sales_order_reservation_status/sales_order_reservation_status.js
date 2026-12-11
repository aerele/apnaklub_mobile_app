// Copyright (c) 2026, Nirali Satapara and contributors
// For license information, please see license.txt

frappe.provide("apnaklub.so_reservation");

frappe.query_reports["Sales Order Reservation Status"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "customer",
			label: __("Customer"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			description: __("A group warehouse includes all its shelves"),
		},
		{
			fieldname: "order_id",
			label: __("Order Id"),
			fieldtype: "Data",
		},
		{
			fieldname: "has_pick_list",
			label: __("Has Pick List"),
			fieldtype: "Check",
			default: 0,
		},
	],
	formatter(value, row, column, data, default_formatter) {
		// Data columns are shown as typed: Frappe's Data formatter does not escape, and order_id comes from
		// users and the mobile feed, so escape the text before it reaches the page
		if (["order_id", "warehouse", "status"].includes(column.fieldname)) {
			value = frappe.utils.escape_html(value == null ? "" : String(value));
		}
		value = default_formatter(value, row, column, data);
		// a Data column, so the report does not need read access to Pick List; shown as a link here
		if (column.fieldname === "pick_list" && data && data.pick_list) {
			const name = data.pick_list;
			value = `<a href="/app/pick-list/${encodeURIComponent(name)}">${frappe.utils.escape_html(
				name
			)}</a>`;
		}
		// the cell value stays the item count (sort, filter), the button opens the items dialog
		if (column.fieldname === "items" && data && data.sales_order) {
			const label = __("Show Items ({0})", [cint(data.items)]);
			value = `<button type="button" class="btn btn-xs so-show-items" data-sales-order="${frappe.utils.escape_html(
				data.sales_order
			)}">${frappe.utils.escape_html(label)}</button>`;
		}
		return value;
	},

	get_datatable_options(options) {
		// the row checkboxes only serve Close Sales Orders: users who cannot edit Sales Orders (e.g. Stock User,
		// who may open the report to see reserved stock) get neither, like the button in onload
		return Object.assign(options, { checkboxColumn: frappe.model.can_write("Sales Order") });
	},

	after_datatable_render(datatable) {
		// query_report.render_datatable() calls datatable.refresh(data, columns) for every new result
		// (refresh button, filter change, after closing). frappe-datatable keeps the ticks in
		// rowmanager.checkMap by row POSITION and body-renderer re-applies them (highlightCheckedRows),
		// so without this a different order at the same position would still be ticked.
		if (datatable.options.checkboxColumn) {
			datatable.rowmanager.checkAll(false);
		}
	},

	onload(report) {
		apnaklub.so_reservation.add_button_style();
		apnaklub.so_reservation.bind_show_items(report);
		apnaklub.so_reservation.listen_for_close_done();
		if (!frappe.model.can_write("Sales Order")) {
			return;
		}
		report.page.add_inner_button(__("Close Sales Orders"), () => apnaklub.so_reservation.close_checked());
	},
};

// the same limit as MAX_ORDERS_PER_CLOSE in the report's .py
apnaklub.so_reservation.MAX_ORDERS = 200;

// The Show Items button: white with a dark border and dark text, short enough to fit inside a table row;
// light grey on hover and on keyboard focus
// (:focus-visible, so it does not stay grey after the items dialog returns focus to it).
// Theme tokens (--fg-color, --text-color, --control-bg) keep it readable in dark mode; the rule is added once
// per page load
apnaklub.so_reservation.add_button_style = function () {
	if (document.getElementById("so-show-items-style")) {
		return;
	}
	$("<style id='so-show-items-style'>")
		.text(
			".btn.so-show-items { background-color: var(--fg-color); color: var(--text-color);" +
				" border: 1px solid var(--text-color); padding: 0 8px; line-height: 20px; }" +
				" .btn.so-show-items:hover, .btn.so-show-items:focus-visible { background-color: var(--control-bg);" +
				" color: var(--text-color); }"
		)
		.appendTo("head");
};

apnaklub.so_reservation.METHOD =
	"apnaklub_mobile_app.apnaklub_mobile_app.report.sales_order_reservation_status.sales_order_reservation_status.close_sales_orders";

apnaklub.so_reservation.get_checked_rows = function () {
	const report = frappe.query_report;
	// with no result the datatable is hidden, but get_checked_items would still read the old ticks
	if (!report.datatable || !report.data || !report.data.length) {
		return [];
	}
	return report.get_checked_items().filter((row) => row && row.sales_order);
};

apnaklub.so_reservation.close_checked = function () {
	const rows = apnaklub.so_reservation.get_checked_rows();
	if (!rows.length) {
		// frappe.throw would also raise an uncaught error from this click handler
		frappe.msgprint({ message: __("Please select Sales Orders to close"), indicator: "red" });
		return;
	}

	if (rows.length > apnaklub.so_reservation.MAX_ORDERS) {
		frappe.msgprint({
			message: __("You can close at most {0} Sales Orders at a time. Select fewer and run it again.", [
				apnaklub.so_reservation.MAX_ORDERS,
			]),
			indicator: "red",
		});
		return;
	}

	const question =
		rows.length === 1
			? __("Close {0} Sales Order?", [rows.length])
			: __("Close {0} Sales Orders?", [rows.length]);
	frappe.confirm(question, () => apnaklub.so_reservation.close(rows.map((row) => row.sales_order)));
};

apnaklub.so_reservation.close = function (names) {
	// Enter on the focused "Yes" button runs this callback twice (Frappe's key handler and the click).
	if (apnaklub.so_reservation.closing) {
		return;
	}
	apnaklub.so_reservation.closing = true;
	frappe.call({
		method: apnaklub.so_reservation.METHOD,
		args: { names: names },
		type: "POST",
		freeze: true,
		freeze_message: __("Closing Sales Orders..."),
		callback: (r) => {
			if (!r.message) {
				return;
			}
			frappe.msgprint({
				title: __("Close Sales Orders"),
				indicator: r.message.queued ? "blue" : r.message.skipped.length ? "orange" : "green",
				message: apnaklub.so_reservation.get_result_message(r.message),
			});
			frappe.query_report.refresh();
		},
		always: () => {
			apnaklub.so_reservation.closing = false;
		},
	});
};

apnaklub.so_reservation.listen_for_close_done = function () {
	// the background job (close_orders_in_background) publishes this to the user who started it, after its
	// commit; off() first so opening the report again does not stack listeners
	frappe.realtime.off("so_reservation_close_done");
	frappe.realtime.on("so_reservation_close_done", () => {
		const route = frappe.get_route();
		if (route[0] === "query-report" && route[1] === "Sales Order Reservation Status") {
			frappe.query_report.refresh();
		}
	});
};

apnaklub.so_reservation.get_result_message = function ({ queued, message }) {
	if (queued) {
		// more than a handful: the server closes them in a background job and sends a message when done
		return __("Closing {0} Sales Orders in the background. You will get a message when it is done.", [
			queued,
		]);
	}
	// built and escaped on the server (get_summary_html): "N closed" and the skipped orders with their reasons
	return message;
};

apnaklub.so_reservation.ITEMS_METHOD =
	"apnaklub_mobile_app.apnaklub_mobile_app.report.sales_order_reservation_status.sales_order_reservation_status.get_order_items";

apnaklub.so_reservation.bind_show_items = function (report) {
	// one delegated handler on the report page; the namespaced off() keeps a second onload from doubling it
	report.page.wrapper
		.off("click.so_show_items keydown.so_show_items")
		.on("click.so_show_items", ".so-show-items", (event) =>
			apnaklub.so_reservation.show_items($(event.currentTarget))
		)
		// frappe-datatable cancels every Enter keydown inside the table (keyboard.js), which stops the
		// button's own click, so Enter is handled here (show_items ignores a second call while loading)
		.on("keydown.so_show_items", ".so-show-items", (event) => {
			if (event.key === "Enter") {
				event.preventDefault();
				apnaklub.so_reservation.show_items($(event.currentTarget));
			}
		});
};

apnaklub.so_reservation.show_items = function ($button) {
	if ($button.prop("disabled")) {
		return;
	}
	const sales_order = $button.attr("data-sales-order");
	$button.prop("disabled", true);
	frappe.call({
		method: apnaklub.so_reservation.ITEMS_METHOD,
		args: { sales_order: sales_order },
		callback: (r) => {
			if (r.message) {
				apnaklub.so_reservation.open_items_dialog(r.message, $button);
			}
		},
		always: () => {
			$button.prop("disabled", false);
		},
	});
};

apnaklub.so_reservation.refocus = function ($button) {
	// Bootstrap finishes hiding the modal after this hook and blurs the page, so focus goes back a moment later
	setTimeout(() => $button.closest("body").length && $button.trigger("focus"), 50);
};

apnaklub.so_reservation.open_items_dialog = function (result, $button) {
	const dialog = new frappe.ui.Dialog({
		title: frappe.utils.escape_html(__("Items in {0}", [result.sales_order])),
		size: "large",
		fields: [{ fieldtype: "HTML", fieldname: "items_html" }],
		// the datatable may have been redrawn meanwhile: only a button still on the page can take focus
		on_hide: () => apnaklub.so_reservation.refocus($button),
	});
	dialog.fields_dict.items_html.$wrapper.html(apnaklub.so_reservation.get_items_html(result));
	dialog.show();
};

apnaklub.so_reservation.get_items_html = function (result) {
	const escape = frappe.utils.escape_html;
	const cell = (value) => escape(value || "");
	const rows = result.items.map((line) => {
		const item =
			line.item_name && line.item_name !== line.item_code
				? `${line.item_code}: ${line.item_name}`
				: line.item_code;
		return `<tr>
			<td>${cell(item)}</td>
			<td>${cell(line.item_group)}</td>
			<td>${cell(line.warehouse)}</td>
			<td class="text-right">${escape(format_number(line.reserved_qty))}</td>
			<td>${cell(line.stock_uom)}</td>
		</tr>`;
	});
	const headers = [__("Item"), __("Item Group"), __("Warehouse"), __("Reserved Qty"), __("UOM")];
	const head = headers
		.map((label, index) => `<th${index === 3 ? ' class="text-right"' : ""}>${escape(label)}</th>`)
		.join("");

	const lines = [
		`<div class="so-items-scroll" style="overflow-x: auto; max-width: 100%;">
			<table class="table table-bordered table-sm so-items-table" style="margin-bottom: 0;">
				<thead><tr>${head}</tr></thead>
				<tbody>${rows.join("")}</tbody>
			</table>
		</div>`,
		`<p class="so-items-total" style="margin-top: 10px;"><b>${escape(__("Total Reserved"))}: ${escape(
			format_number(result.total_reserved)
		)}</b></p>`,
	];
	const warehouse = frappe.query_report.get_filter_value("warehouse");
	if (warehouse) {
		lines.push(
			`<p class="so-items-warehouse-note text-muted">${escape(
				__("The report's Reserved Qty counts only {0}.", [warehouse])
			)}</p>`
		);
	}
	return lines.join("");
};
