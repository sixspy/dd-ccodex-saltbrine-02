/**
 * 盐田晒卤结晶台 — 前端共用脚本（Vue3 CDN + 原生 DOM）
 */
(function () {
  const TOKEN_KEY = "saltbrine_session_token";
  const USER_KEY = "saltbrine_session_user";

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function setSession(token, profile) {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(profile || {}));
  }

  function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
  }

  function getUser() {
    try {
      return JSON.parse(localStorage.getItem(USER_KEY) || "{}");
    } catch (_e) {
      return {};
    }
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    const token = getToken();
    if (token) {
      opts.headers["X-Saltbrine-Token"] = token;
    }
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, opts);
    let data = null;
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    } else {
      data = { raw: await res.text() };
    }
    if (!res.ok) {
      const msg =
        (data && data.detail && (data.detail.message || data.detail)) ||
        (data && data.message) ||
        "请求失败";
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function requireAuth(redirectLogin) {
    if (!getToken()) {
      if (redirectLogin !== false) {
        window.location.href = "/login";
      }
      return false;
    }
    return true;
  }

  function mountTopbar(active) {
    const el = document.getElementById("sb-topbar-mount");
    if (!el) return;
    const user = getUser();
    const links = [
      { href: "/index", label: "总览", key: "index" },
      { href: "/ponds", label: "纳潮池账", key: "ponds" },
      { href: "/evaporate", label: "蒸发卤度", key: "evaporate" },
      { href: "/seal", label: "卤度封存", key: "seal" },
      { href: "/crystal", label: "结晶分级", key: "crystal" },
      { href: "/mounds", label: "堆坨入库", key: "mounds" },
      { href: "/ship", label: "发运扣坨", key: "ship" },
      { href: "/stubs", label: "外置空桩", key: "stubs" },
    ];
    const nav = links
      .map(function (l) {
        const cls = l.key === active ? "sb-active" : "";
        return '<a class="' + cls + '" href="' + l.href + '">' + l.label + "</a>";
      })
      .join("");
    el.innerHTML =
      '<header class="sb-topbar">' +
      '<span class="sb-brand">盐田晒卤结晶台</span>' +
      '<nav class="sb-nav">' +
      nav +
      "</nav>" +
      '<div class="sb-user">' +
      (user.display_name || user.username || "未命名") +
      " · " +
      (user.role === "writer" ? "写权限" : "只读") +
      '<br><button type="button" class="sb-btn sb-btn-secondary" id="sb-logout-btn" style="margin-top:4px;padding:2px 8px;font-size:12px">退出</button>' +
      "</div>" +
      "</header>";
    const logout = document.getElementById("sb-logout-btn");
    if (logout) {
      logout.addEventListener("click", async function () {
        try {
          await api("/api/auth/logout", { method: "POST" });
        } catch (_e) {
          /* 忽略 */
        }
        clearSession();
        window.location.href = "/login";
      });
    }
  }

  function showAlert(containerId, message, isError) {
    const box = document.getElementById(containerId);
    if (!box) return;
    box.className = "sb-alert " + (isError ? "sb-alert-error" : "sb-alert-ok");
    box.textContent = message;
    box.classList.remove("sb-hidden");
  }

  /** 静态表单只绑定一次 submit：pageXxx() 成功后会重入刷新，若重复 addEventListener
   *  会让一次点击扇出多个相同 POST（发运扣余为资金/库存路径，尤须避免）。 */
  function bindSubmitOnce(form, handler) {
    if (!form || form.dataset.sbSubmitBound === "1") return;
    form.dataset.sbSubmitBound = "1";
    form.addEventListener("submit", handler);
  }

  function formatTon(v) {
    const n = Number(v);
    if (Number.isNaN(n)) return "—";
    return n.toFixed(2) + " 吨";
  }

  function renderTable(tbodyId, rows, columns) {
    const tb = document.getElementById(tbodyId);
    if (!tb) return;
    if (!rows || !rows.length) {
      tb.innerHTML = '<tr><td colspan="' + columns.length + '">暂无数据</td></tr>';
      return;
    }
    tb.innerHTML = rows
      .map(function (row) {
        const tds = columns
          .map(function (col) {
            let val = row[col.key];
            if (col.format) val = col.format(val, row);
            return "<td>" + (val == null ? "—" : val) + "</td>";
          })
          .join("");
        return "<tr>" + tds + "</tr>";
      })
      .join("");
  }

  async function pageIndex() {
    requireAuth();
    mountTopbar("index");
    const data = await api("/api/dashboard/summary");
    const meta = await api("/api/meta");
    document.getElementById("sb-meta-name").textContent = meta.name;
    document.getElementById("sb-meta-chain").textContent = meta.main_chain;
    document.getElementById("sb-stat-ponds").textContent = (data.ponds || []).length;
    document.getElementById("sb-stat-unsealed").textContent = data.unsealed_evap_count || 0;
    document.getElementById("sb-stat-yards").textContent = (data.yards || []).length;
    document.getElementById("sb-stat-ships").textContent = (data.recent_shipments || []).length;
    renderTable("sb-ship-tbody", data.recent_shipments, [
      { key: "ship_code" },
      { key: "consignee" },
      { key: "ship_ton", format: formatTon },
      { key: "shipped_at" },
    ]);
  }

  async function pageLogin() {
    const form = document.getElementById("sb-login-form");
    if (!form) return;
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      const fd = new FormData(form);
      try {
        const res = await api("/api/auth/login", {
          method: "POST",
          body: {
            username: fd.get("username"),
            password: fd.get("password"),
          },
        });
        setSession(res.token, {
          username: res.username,
          role: res.role,
          display_name: res.display_name,
        });
        window.location.href = "/index";
      } catch (err) {
        showAlert("sb-login-alert", err.message || "登录失败", true);
      }
    });
  }

  async function pagePonds() {
    requireAuth();
    mountTopbar("ponds");
    const list = await api("/api/tide/ledgers");
    renderTable("sb-tide-tbody", list.items, [
      { key: "pond_code" },
      { key: "tide_date" },
      { key: "inflow_cubic" },
      { key: "salinity_start" },
      { key: "salinity_end" },
      { key: "recorder" },
    ]);
    const user = getUser();
  const form = document.getElementById("sb-tide-form");
    if (form && user.role === "writer") {
      form.classList.remove("sb-hidden");
      bindSubmitOnce(form, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/tide/ledgers", {
            method: "POST",
            body: {
              pond_code: fd.get("pond_code"),
              tide_date: fd.get("tide_date"),
              inflow_cubic: parseFloat(fd.get("inflow_cubic")),
              salinity_start: parseFloat(fd.get("salinity_start")),
              salinity_end: parseFloat(fd.get("salinity_end")),
              note: fd.get("note") || "",
            },
          });
          showAlert("sb-ponds-alert", "纳潮账已登记", false);
          pagePonds();
        } catch (err) {
          showAlert("sb-ponds-alert", err.message, true);
        }
      });
    }
  }

  async function pageEvaporate() {
    requireAuth();
    mountTopbar("evaporate");
    const list = await api("/api/evap/readings");
    renderTable("sb-evap-tbody", list.items, [
      { key: "pool_code" },
      { key: "sampled_at" },
      { key: "brix_value" },
      { key: "refract_source" },
      { key: "operator_name" },
    ]);
    const form = document.getElementById("sb-evap-form");
    const user = getUser();
    if (form && user.role === "writer") {
      bindSubmitOnce(form, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/evap/readings/manual", {
            method: "POST",
            body: {
              pool_code: fd.get("pool_code"),
              brix_value: parseFloat(fd.get("brix_value")),
              surface_temp_c: parseFloat(fd.get("surface_temp_c")),
              tide_ledger_id: fd.get("tide_ledger_id")
                ? parseInt(fd.get("tide_ledger_id"), 10)
                : null,
            },
          });
          showAlert("sb-evap-alert", "卤度采集已保存", false);
          pageEvaporate();
        } catch (err) {
          showAlert("sb-evap-alert", err.message, true);
        }
      });
    }
  }

  async function pageSeal() {
    requireAuth();
    mountTopbar("seal");
    const sealed = await api("/api/seal/list");
    renderTable("sb-seal-tbody", sealed.items, [
      { key: "seal_code" },
      { key: "pool_code" },
      { key: "sealed_brix" },
      { key: "witness" },
      { key: "status" },
    ]);
    const unsealed = await api("/api/evap/unsealed");
    const tb = document.getElementById("sb-unsealed-tbody");
    const user = getUser();
    if (tb) {
      if (!unsealed.items || !unsealed.items.length) {
        tb.innerHTML = '<tr><td colspan="5">全部采集已封存</td></tr>';
      } else {
        tb.innerHTML = unsealed.items
          .map(function (row) {
            const btn =
              user.role === "writer"
                ? '<button type="button" class="sb-btn" data-seal-id="' +
                  row.id +
                  '">封存快照</button>'
                : "—";
            return (
              "<tr><td>" +
              row.id +
              "</td><td>" +
              row.pool_code +
              "</td><td>" +
              row.brix_value +
              "</td><td>" +
              row.sampled_at +
              "</td><td>" +
              btn +
              "</td></tr>"
            );
          })
          .join("");
      }
      tb.querySelectorAll("[data-seal-id]").forEach(function (btn) {
        btn.addEventListener("click", async function () {
          const id = parseInt(btn.getAttribute("data-seal-id"), 10);
          try {
            await api("/api/seal/create", {
              method: "POST",
              body: { evap_reading_id: id, witness: "" },
            });
            showAlert("sb-seal-alert", "快照已封存", false);
            pageSeal();
          } catch (err) {
            showAlert("sb-seal-alert", err.message, true);
          }
        });
      });
    }
  }

  async function pageCrystal() {
    requireAuth();
    mountTopbar("crystal");
    const certs = await api("/api/crystal/certs");
    renderTable("sb-cert-tbody", certs.items, [
      { key: "cert_code" },
      { key: "seal_code" },
      { key: "grade_class" },
      { key: "net_ton", format: formatTon },
      { key: "qualified", format: function (v) {
          return v ? "合格（证面印泥）" : "不合格";
        } },
      {
        key: "recheck_result",
        format: function (v) {
          if (v === "fail") return "未过·暂扣红灯";
          if (v === "pass") return "通过·绿灯恢复";
          return "无复检";
        },
      },
    ]);
    const user = getUser();
    const recheckForm = document.getElementById("sb-recheck-form");
    if (recheckForm && user.role === "writer") {
      bindSubmitOnce(recheckForm, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(recheckForm);
        try {
          await api("/api/crystal/recheck", {
            method: "POST",
            body: {
              cert_id: parseInt(fd.get("cert_id"), 10),
              result: fd.get("result"),
              reason: fd.get("reason") || "",
              witness: fd.get("witness") || "",
            },
          });
          showAlert("sb-crystal-alert", "复检结论已登记，证灯与发运闸口已按最新结论裁定", false);
          pageCrystal();
        } catch (err) {
          showAlert("sb-crystal-alert", err.message, true);
        }
      });
    }
    const form = document.getElementById("sb-grade-form");
    if (form && user.role === "writer") {
      bindSubmitOnce(form, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/crystal/issue", {
            method: "POST",
            body: {
              brine_seal_id: parseInt(fd.get("brine_seal_id"), 10),
              grade_class: fd.get("grade_class"),
              net_ton: parseFloat(fd.get("net_ton")),
              moisture_pct: parseFloat(fd.get("moisture_pct")),
            },
          });
          showAlert("sb-crystal-alert", "正式分级证已签发", false);
          pageCrystal();
        } catch (err) {
          showAlert("sb-crystal-alert", err.message, true);
        }
      });
    }
  }

  async function pageMounds() {
    requireAuth();
    mountTopbar("mounds");
    const mounds = await api("/api/mound/list");
    renderTable("sb-mound-tbody", mounds.items, [
      { key: "mound_code" },
      { key: "yard_slot" },
      { key: "cert_code" },
      {
        key: "lamp",
        format: function (v, row) {
          if (v === "red") return "🔴 " + ((row.lamp_reasons || []).join("；") || "证不可用");
          return "🟢 证合格" + (row.recheck_result === "pass" ? "（复检通过）" : "");
        },
      },
      { key: "stacked_ton", format: formatTon },
      { key: "remain_ton", format: formatTon },
    ]);
    const form = document.getElementById("sb-mound-form");
    const user = getUser();
    if (form && user.role === "writer") {
      bindSubmitOnce(form, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/mound/stack", {
            method: "POST",
            body: {
              grade_cert_id: parseInt(fd.get("grade_cert_id"), 10),
              yard_slot: fd.get("yard_slot"),
              stacked_ton: parseFloat(fd.get("stacked_ton")),
            },
          });
          showAlert("sb-mound-alert", "堆坨入库完成", false);
          pageMounds();
        } catch (err) {
          showAlert("sb-mound-alert", err.message, true);
        }
      });
    }
  }

  /** 甲口径证灯纯判定：有效绿灯 = 未作废 + 证面合格 + 最新复检非 fail + 快照封存。
   *  CRY-02 假绿：qualified 仍为 1 但最新复检 result=fail → 必须红灯。 */
  function shipLampState(row) {
    const reasons = [];
    if (Number(row.voided) === 1 || row.voided === true) reasons.push("分级证已作废");
    if (Number(row.qualified) !== 1 && row.qualified !== true) reasons.push("分级证未合格");
    if (row.recheck_result === "fail") {
      reasons.push("复检未过已暂扣（GRADE_HOLD），证面旧合格印泥不得作绿灯");
    }
    if (row.seal_status && row.seal_status !== "sealed") reasons.push("关联卤度快照未封存");
    if (Array.isArray(row.reasons) && row.reasons.length && !reasons.length) {
      row.reasons.forEach(function (r) { if (r) reasons.push(r); });
    }
    return { lamp: reasons.length ? "red" : "green", reasons: reasons };
  }

  let shipLampCache = [];

  function renderShipLamps(items) {
    shipLampCache = items || [];
    const box = document.getElementById("sb-ship-lamp");
    if (!box) return;
    if (!shipLampCache.length) {
      box.innerHTML = '<p class="sb-footnote">暂无堆坨证灯数据</p>';
      return;
    }
    box.innerHTML = shipLampCache
      .map(function (r) {
        const st = shipLampState(r);
        const reasons = st.reasons.length
          ? '<div class="sb-lamp-reasons">' +
            st.reasons.map(function (x) { return "<span>⚠ " + escapeHtml(x) + "</span>"; }).join("") +
            "</div>"
          : '<div class="sb-lamp-ok">✓ 证印泥与复检结论一致，准予秤读扣余</div>';
        return (
          '<article class="sb-lamp-card sb-lamp-' + st.lamp + '">' +
          '<div class="sb-lamp-head">' +
          '<span class="sb-lamp-dot sb-lamp-dot-' + st.lamp + '" aria-hidden="true"></span>' +
          "<strong>" + escapeHtml(r.mound_code || ("坨#" + r.mound_id)) + "</strong>" +
          '<span class="sb-lamp-code">' + escapeHtml(r.cert_code || "") + "</span>" +
          '<span class="sb-lamp-tag sb-lamp-tag-' + st.lamp + '">' +
          (st.lamp === "green" ? "绿灯" : "红灯") + "</span>" +
          "</div>" +
          '<div class="sb-lamp-meta">垛位 ' + escapeHtml(r.yard_slot || "—") +
          " · 余盐 " + formatTon(r.remain_ton) + " · 复检 " +
          escapeHtml(r.recheck_result || "无") + "</div>" +
          reasons +
          '<button type="button" class="sb-btn sb-btn-secondary sb-lamp-pick" ' +
          'data-mound-id="' + r.mound_id + '" data-lamp="' + st.lamp + '">选用此坨</button>' +
          "</article>"
        );
      })
      .join("");
    box.querySelectorAll(".sb-lamp-pick").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const input = document.querySelector('#sb-ship-form [name="mound_id"]');
        const lamp = btn.getAttribute("data-lamp");
        if (input) input.value = btn.getAttribute("data-mound-id");
        showAlert(
          "sb-ship-alert",
          "已选用堆坨 " + btn.getAttribute("data-mound-id") + "（" +
            (lamp === "green" ? "绿灯，仍须完成秤房三项勾验" : "红灯，禁止扣坨发运") + "）",
          lamp !== "green"
        );
      });
    });
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function pageShip() {
    requireAuth();
    mountTopbar("ship");
    const ships = await api("/api/ship/list");
    renderTable("sb-ship-tbody", ships.items, [
      { key: "ship_code" },
      { key: "mound_code" },
      { key: "ship_ton", format: formatTon },
      { key: "consignee" },
      { key: "shipped_at" },
    ]);
    try {
      const lampData = await api("/api/ship/lamp");
      renderShipLamps(lampData.items || []);
    } catch (_lampErr) {
      renderShipLamps([]);
      showAlert("sb-ship-alert", "证灯数据装载失败：" + (_lampErr.message || "未知错误"), true);
    }
    const form = document.getElementById("sb-ship-form");
    const user = getUser();
    if (form && user.role === "writer") {
      bindSubmitOnce(form, async function (ev) {
        ev.preventDefault();
        const fd = new FormData(form);
        const moundId = parseInt(fd.get("mound_id"), 10);
        const sealRead = !!form.querySelector('[data-sb-ritual="seal-read"]').checked;
        const scaleZero = !!form.querySelector('[data-sb-ritual="scale-zero"]').checked;
        const witness = (fd.get("witness") || "").toString().trim();

        // 页面层假绿闸：所选坨证灯为红则直接拦下，不发请求。
        const lampRow = shipLampCache.find(function (r) { return Number(r.mound_id) === moundId; });
        if (lampRow) {
          const st = shipLampState(lampRow);
          if (st.lamp === "red") {
            showAlert("sb-ship-alert", "证灯红灯，禁止扣坨秤读：" + st.reasons.join("；"), true);
            return;
          }
        }
        // 南堤秤房规程：对读印泥 → 刮砣校零 → 司磅长竹册双签，缺一不可。
        if (!sealRead) {
          showAlert("sb-ship-alert", "规程未竟：须先对读分级证印泥与复检结论，再准许扣坨余盐秤读。", true);
          return;
        }
        if (!scaleZero) {
          showAlert("sb-ship-alert", "规程未竟：石秤砣结盐须刮净再校零；缺证坨不得借临时砝码顶替。", true);
          return;
        }
        if (!witness) {
          showAlert("sb-ship-alert", "规程未竟：司磅长须在竹册证人栏双签后方可发运。", true);
          return;
        }
        try {
          await api("/api/ship/dispatch", {
            method: "POST",
            body: {
              mound_id: moundId,
              ship_ton: parseFloat(fd.get("ship_ton")),
              consignee: fd.get("consignee"),
              seal_checked: sealRead,
              scale_zeroed: scaleZero,
              witness: witness,
            },
          });
          showAlert("sb-ship-alert", "发运扣余已按甲口径同事务记账，扣余日志与发运单骑缝对齐。", false);
          pageShip();
        } catch (err) {
          showAlert("sb-ship-alert", err.message, true);
        }
      });
    }
  }

  async function pageStubs() {
    requireAuth();
    mountTopbar("stubs");
    async function refresh() {
      const r = await api("/api/stubs/refract/status");
      const h = await api("/api/stubs/humidity/status");
      document.getElementById("sb-refract-status").textContent = JSON.stringify(r, null, 2);
      document.getElementById("sb-humidity-status").textContent = JSON.stringify(h, null, 2);
    }
    await refresh();
    const user = getUser();
    if (user.role === "writer") {
      document.getElementById("sb-stub-actions").classList.remove("sb-hidden");
    }
    document.getElementById("sb-refract-connect").addEventListener("click", async function () {
      const cable = document.getElementById("sb-cable-id").value;
      await api("/api/stubs/refract/connect", { method: "POST", body: { cable_id: cable } });
      await refresh();
    });
    document.getElementById("sb-humidity-pair").addEventListener("click", async function () {
      const sn = document.getElementById("sb-sensor-sn").value;
      await api("/api/stubs/humidity/pair", { method: "POST", body: { sensor_sn: sn } });
      await refresh();
    });
  }

  /** 页面入口由 body[data-sb-page] 决定 */
  document.addEventListener("DOMContentLoaded", function () {
    const page = document.body.getAttribute("data-sb-page");
    const map = {
      login: pageLogin,
      index: pageIndex,
      ponds: pagePonds,
      evaporate: pageEvaporate,
      seal: pageSeal,
      crystal: pageCrystal,
      mounds: pageMounds,
      ship: pageShip,
      stubs: pageStubs,
    };
    if (page && map[page]) {
      map[page]().catch(function (err) {
        console.error(err);
        if (page !== "login") {
          showAlert("sb-global-alert", err.message || "加载失败", true);
        }
      });
    }
  });

  window.SaltbrineUI = {
    api: api,
    getToken: getToken,
    requireAuth: requireAuth,
    mountTopbar: mountTopbar,
    showAlert: showAlert,
    renderTable: renderTable,
    shipLampState: shipLampState,
    escapeHtml: escapeHtml,
  };
})();