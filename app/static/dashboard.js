// Дашборд: сортировка таблицы, график расходов, детализация показателей.
(function () {
  "use strict";

  const cfg = window.DASHBOARD;

  // --- форматирование -------------------------------------------------------------

  function rub(kopecks) {
    const hasKop = kopecks % 100 !== 0;
    return (kopecks / 100).toLocaleString("ru-RU", {
      minimumFractionDigits: hasKop ? 2 : 0,
      maximumFractionDigits: 2,
    }) + " ₽";
  }

  function ddmmyyyy(iso) {
    const [y, m, d] = iso.split("-");
    return `${d}.${m}.${y}`;
  }

  // --- сортировка таблицы «товар × площадка» ------------------------------------

  document.querySelectorAll("table.sortable").forEach((table) => {
    const headers = table.querySelectorAll("th[data-sort]");
    headers.forEach((th, index) => {
      th.addEventListener("click", () => {
        const asc = th.getAttribute("aria-sort") !== "ascending";
        headers.forEach((h) => h.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", asc ? "ascending" : "descending");

        const numeric = th.dataset.sort === "num";
        const tbody = table.tBodies[0];
        const rows = Array.from(tbody.rows);
        rows.sort((a, b) => {
          const va = a.cells[index].dataset.value;
          const vb = b.cells[index].dataset.value;
          const cmp = numeric ? Number(va) - Number(vb) : va.localeCompare(vb, "ru");
          return asc ? cmp : -cmp;
        });
        rows.forEach((row) => tbody.appendChild(row));
      });
    });
  });

  // --- график расходов -------------------------------------------------------------

  const canvas = document.getElementById("expenses-chart");
  if (canvas && window.Chart) {
    // Категориальные цвета в фиксированном порядке: вид расхода всегда одного цвета.
    const colors = { commission: "#257de0", logistics: "#f47230", ads: "#00b894" };
    new Chart(canvas, {
      type: "bar",
      data: {
        labels: cfg.chart.labels,
        datasets: cfg.chart.datasets.map((ds) => ({
          label: ds.label,
          data: ds.data,
          backgroundColor: colors[ds.key],
          borderColor: "#ffffff",
          borderWidth: { right: 2 },
          borderSkipped: false,
          maxBarThickness: 36,
        })),
      },
      options: {
        indexAxis: "y",
        maintainAspectRatio: false,
        scales: {
          x: { stacked: true, grid: { color: "#eeeeee" }, ticks: { color: "#666666", callback: (v) => v.toLocaleString("ru-RU") + " ₽" } },
          y: { stacked: true, grid: { display: false }, ticks: { color: "#191919" } },
        },
        plugins: {
          legend: { position: "top", align: "start", labels: { color: "#666666", boxWidth: 12 } },
          tooltip: {
            callbacks: {
              label: (ctx) => `${ctx.dataset.label}: ${rub(Math.round(ctx.parsed.x * 100))}`,
            },
          },
        },
      },
    });
  }

  // --- детализация -------------------------------------------------------------------

  // Какие разделы показывать для каждого показателя.
  const SECTIONS = {
    revenue: ["sales", "returns"],
    returns: ["returns"],
    cogs: ["allocations", "returns"],
    expenses: ["expenses"],
    profit: ["sales", "returns", "allocations", "expenses"],
    stock: ["lots"],
  };

  const TABLES = {
    sales: {
      title: "Продажи",
      sumField: "revenue",
      sumLabel: "выручка",
      columns: [
        ["Дата", (r) => ddmmyyyy(r.sale_date)],
        ["Площадка", (r) => r.marketplace_name],
        ["Товар", (r) => r.product_name],
        ["Кол-во, шт.", (r) => r.qty, true],
        ["Цена", (r) => rub(r.unit_price), true],
        ["Выручка", (r) => rub(r.revenue), true],
        ["Себестоимость FIFO", (r) => rub(r.cogs), true],
      ],
    },
    returns: {
      title: "Возвраты (вычитаются из выручки и себестоимости)",
      sumField: "amount",
      sumLabel: "сумма",
      columns: [
        ["Дата возврата", (r) => ddmmyyyy(r.return_date)],
        ["Продажа от", (r) => ddmmyyyy(r.sale_date)],
        ["Площадка", (r) => r.marketplace_name],
        ["Товар", (r) => r.product_name],
        ["Кол-во, шт.", (r) => r.qty, true],
        ["Сумма по цене продажи", (r) => rub(r.amount), true],
        ["Себестоимость вернулась", (r) => rub(r.cost), true],
      ],
    },
    allocations: {
      title: "Списание партий по FIFO",
      sumField: "cost",
      sumLabel: "себестоимость",
      columns: [
        ["Продажа", (r) => `${ddmmyyyy(r.sale_date)} · ${r.marketplace_name}`],
        ["Товар", (r) => r.product_name],
        ["Партия от", (r) => ddmmyyyy(r.purchase_date)],
        ["Списано, шт.", (r) => r.qty, true],
        ["Цена закупки", (r) => rub(r.unit_cost), true],
        ["Себестоимость", (r) => rub(r.cost), true],
      ],
    },
    expenses: {
      title: "Расходы площадок",
      sumField: "amount",
      sumLabel: "расходы",
      columns: [
        ["Дата", (r) => ddmmyyyy(r.expense_date)],
        ["Площадка", (r) => r.marketplace_name],
        ["Товар", (r) => r.product_name],
        ["Вид", (r) => r.expense_label],
        ["Сумма", (r) => rub(r.amount), true],
      ],
    },
    lots: {
      title: "Партии в остатке",
      sumField: "value_left",
      sumLabel: "стоимость остатка",
      columns: [
        ["Товар", (r) => r.product_name],
        ["Партия от", (r) => ddmmyyyy(r.purchase_date)],
        ["Поступило, шт.", (r) => r.qty_in, true],
        ["Осталось, шт.", (r) => r.qty_left, true],
        ["Цена закупки", (r) => rub(r.unit_cost), true],
        ["Стоимость остатка", (r) => rub(r.value_left), true],
      ],
    },
  };

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function sum(rows, field) {
    return rows.reduce((acc, r) => acc + r[field], 0);
  }

  function renderTable(key, rows) {
    const spec = TABLES[key];
    const wrap = document.createElement("div");
    wrap.appendChild(el("h3", `${spec.title} — ${spec.sumLabel} ${rub(sum(rows, spec.sumField))}`));
    if (!rows.length) {
      wrap.appendChild(el("p", "Нет операций.", "muted"));
      return wrap;
    }
    const table = el("table", undefined, "data compact");
    const head = table.createTHead().insertRow();
    spec.columns.forEach(([title, , num]) => head.appendChild(el("th", title, num ? "num" : "")));
    const body = table.createTBody();
    rows.forEach((r) => {
      const tr = body.insertRow();
      spec.columns.forEach(([, get, num]) => tr.appendChild(el("td", String(get(r)), num ? "num" : "")));
    });
    wrap.appendChild(table);
    return wrap;
  }

  const dialog = document.getElementById("details");
  const dialogTitle = document.getElementById("details-title");
  const dialogBody = document.getElementById("details-body");
  dialog.querySelector(".close").addEventListener("click", () => dialog.close());

  async function openDetails(target) {
    const metric = target.dataset.metric;
    // Строка может быть «товар × площадка», только товар или только площадка.
    const row = target.closest("tr");
    const params = new URLSearchParams({ date_from: cfg.dateFrom, date_to: cfg.dateTo });
    if (row && row.dataset.product) params.set("product_id", row.dataset.product);
    // У остатка нет площадки: детализация остатка — только по товару.
    if (row && row.dataset.marketplace && metric !== "stock") params.set("marketplace_id", row.dataset.marketplace);

    dialogTitle.textContent = target.dataset.title || "";
    dialogBody.replaceChildren(el("p", "Загрузка…", "muted"));
    dialog.showModal();

    const resp = await fetch(`/api/details?${params}`);
    const data = await resp.json();
    if (!resp.ok) {
      dialogBody.replaceChildren(el("p", data.detail || "Ошибка загрузки", "neg"));
      return;
    }

    const parts = SECTIONS[metric].map((key) => renderTable(key, data[key]));
    if (metric === "profit") {
      // Те же правила, что в sql/report.sql: возвраты вычитаются из выручки и себестоимости.
      const revenue = sum(data.sales, "revenue") - sum(data.returns, "amount");
      const cogs = sum(data.allocations, "cost") - sum(data.returns, "cost");
      const expenses = sum(data.expenses, "amount");
      const profit = revenue - cogs - expenses;
      const margin = revenue ? ((profit / revenue) * 100).toFixed(1).replace(".", ",") + " %" : "—";
      parts.push(el("p",
        `Прибыль = ${rub(revenue)} − ${rub(cogs)} − ${rub(expenses)} = ${rub(profit)}; маржа ${margin}`,
        "formula"));
    }
    dialogBody.replaceChildren(...parts);
  }

  document.querySelectorAll("[data-metric]").forEach((node) => {
    node.addEventListener("click", () => openDetails(node));
  });
})();
