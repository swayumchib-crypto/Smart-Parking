const AdminApp = {
    root: null,
    user: null,
    page: 'overview',
    refreshTimer: null,
    pageData: null,
    error: '',
    pages: {
        overview: 'Overview',
        slots: 'Slots & zones',
        alerts: 'Alerts',
        analytics: 'Analytics & predictions',
        bookings: 'Bookings',
        users: 'Users',
        settings: 'Facility settings',
    },

    async init() {
        this.root = document.getElementById('adminRoot');
        if (!this.root) return;
        this.root.addEventListener('click', event => void this.handleClick(event));
        this.root.addEventListener('submit', event => void this.handleSubmit(event));
        try {
            this.user = await this.request('/api/auth/me');
            if (this.user.role !== 'admin') {
                await this.request('/api/auth/logout', { method: 'POST' });
                this.user = null;
                this.renderLogin('Administrator access required.');
                return;
            }
            this.renderShell();
            await this.loadPage('overview');
            this.refreshTimer = window.setInterval(() => {
                if (this.page === 'overview') void this.loadPage('overview', false);
            }, 15000);
        } catch (error) {
            this.renderLogin(error.status === 401 ? '' : error.message);
        }
    },

    async request(path, options = {}) {
        const response = await fetch(path, {
            ...options,
            credentials: 'same-origin',
            headers: {
                ...(options.body ? { 'Content-Type': 'application/json' } : {}),
                ...options.headers,
            },
        });
        const body = await response.json();
        if (!response.ok) {
            const error = new Error(body.detail || `Request failed (${response.status}).`);
            error.status = response.status;
            throw error;
        }
        return body;
    },

    renderLogin(message = '') {
        this.root.innerHTML = `
            <main class="admin-login-page">
                <section class="admin-login-card">
                    <a class="public-brand" href="/" aria-label="SmartPark public site">
                        <span class="public-brand-icon" aria-hidden="true">P</span>
                        <span><strong>SmartPark</strong><small>Private administration</small></span>
                    </a>
                    <span class="public-eyebrow">PRIVATE ADMIN ACCESS</span>
                    <h1>Sign in to manage SmartPark</h1>
                    <p class="admin-login-description">Sign in with a SmartPark administrator account. This console is separate from the public parking dashboard.</p>
                    ${message ? `<div class="public-connection-alert">${this.escape(message)}</div>` : ''}
                    <form class="public-form" data-form="admin-login">
                        <label for="adminIdentifier">Admin username or email</label>
                        <input id="adminIdentifier" name="identifier" autocomplete="username" required>
                        <label for="adminPassword">Password</label>
                        <input id="adminPassword" name="password" type="password" autocomplete="current-password" required>
                        <button type="submit" class="public-button public-button-primary public-submit">Sign in</button>
                    </form>
                    <a class="admin-public-link" href="/">← Back to public parking</a>
                </section>
            </main>
        `;
    },

    renderShell() {
        this.root.innerHTML = `
            <div class="admin-shell">
                <aside class="admin-sidebar">
                    <a class="public-brand" href="/" aria-label="SmartPark public site">
                        <span class="public-brand-icon" aria-hidden="true">P</span>
                        <span><strong>SmartPark</strong><small>Admin console</small></span>
                    </a>
                    <nav class="admin-nav" aria-label="Administration">
                        ${Object.entries(this.pages).map(([key, title]) => `
                            <button type="button" class="admin-nav-item" data-admin-page="${key}">${title}</button>
                        `).join('')}
                    </nav>
                    <div class="admin-sidebar-footer">
                        <span class="admin-local-badge">Administrator account</span>
                        <a href="/">Open public site</a>
                    </div>
                </aside>
                <main class="admin-main">
                    <header class="admin-topbar">
                        <div>
                            <h1 id="adminPageTitle">Overview</h1>
                            <span>SmartPark operations</span>
                        </div>
                        <div class="admin-user-actions">
                            <span>${this.escape(this.user.username)} · Administrator</span>
                            <button type="button" class="public-button public-button-quiet" data-action="logout">Sign out</button>
                        </div>
                    </header>
                    <section id="adminContent" class="admin-content" aria-live="polite"></section>
                </main>
            </div>
        `;
    },

    async loadPage(page, updateTitle = true) {
        if (!this.pages[page]) return;
        this.page = page;
        const title = document.getElementById('adminPageTitle');
        if (title && updateTitle) title.textContent = this.pages[page];
        this.root.querySelectorAll('[data-admin-page]').forEach(button => {
            button.classList.toggle('active', button.dataset.adminPage === page);
        });
        const content = document.getElementById('adminContent');
        if (!content) return;
        if (updateTitle) content.innerHTML = '<div class="admin-loading">Loading current data…</div>';
        this.error = '';
        try {
            if (page === 'overview') {
                const [overview, slots, alerts] = await Promise.all([
                    this.request('/api/admin/overview'),
                    this.request('/api/admin/slots'),
                    this.request('/api/admin/alerts'),
                ]);
                this.pageData = { overview, slots, alerts };
            } else if (page === 'slots') {
                this.pageData = await this.request('/api/admin/slots');
            } else if (page === 'alerts') {
                this.pageData = await this.request('/api/admin/alerts');
            } else if (page === 'analytics') {
                const [analytics, predictions] = await Promise.all([
                    this.request('/api/admin/analytics'),
                    this.request('/api/admin/predictions'),
                ]);
                this.pageData = { analytics, predictions };
            } else if (page === 'bookings') {
                this.pageData = await this.request('/api/admin/bookings');
            } else if (page === 'users') {
                this.pageData = await this.request('/api/admin/users');
            } else {
                this.pageData = await this.request('/api/admin/settings');
            }
            this.renderPage();
        } catch (error) {
            if (error.status === 401 || error.status === 403 || error.status === 404) {
                this.renderLogin(error.message);
                return;
            }
            this.error = error.message;
            content.innerHTML = `<div class="public-connection-alert"><strong>Could not load this page</strong><span>${this.escape(error.message)}</span><button type="button" data-action="refresh">Retry</button></div>`;
        }
    },

    renderPage() {
        const content = document.getElementById('adminContent');
        if (!content) return;
        const pages = {
            overview: () => this.renderOverview(),
            slots: () => this.renderSlots(),
            alerts: () => this.renderAlerts(),
            analytics: () => this.renderAnalytics(),
            bookings: () => this.renderBookings(),
            users: () => this.renderUsers(),
            settings: () => this.renderSettings(),
        };
        content.innerHTML = pages[this.page]();
        if (this.page === 'analytics') this.renderCharts();
    },

    renderOverview() {
        const { overview, slots, alerts } = this.pageData;
        const hasSamples = slots.some(slot => slot.isDemo);
        return `
            <div class="admin-page-intro">
                <div><span class="public-eyebrow">LIVE OPERATIONS</span><h2>Parking at a glance</h2></div>
                <button type="button" class="public-button public-button-quiet" data-action="refresh">Refresh data</button>
            </div>
            ${hasSamples ? '<p class="admin-demo-notice">Sample spaces are illustrative. Sensor health, alerts, and forecast training exclude sample data.</p>' : ''}
            <div class="admin-metric-grid">
                ${this.metric('Configured spaces', overview.totalSlots)}
                ${this.metric(hasSamples ? 'Available · samples included' : 'Available', overview.available, 'success')}
                ${this.metric(hasSamples ? 'Occupied · samples included' : 'Occupied', overview.occupied, 'danger')}
                ${this.metric('Sensor health', `${overview.onlineSensors}/${overview.totalSensors}`, 'info')}
                ${this.metric('Active bookings', overview.activeBookings)}
                ${this.metric('Registered users', overview.activeUsers)}
            </div>
            <div class="admin-two-column">
                <section class="admin-panel">
                    <div class="admin-panel-heading"><h2>Sensor status</h2><button type="button" class="admin-text-button" data-admin-page="slots">Manage slots</button></div>
                    ${this.renderCompactSlots(slots.slice(0, 8))}
                </section>
                <section class="admin-panel">
                    <div class="admin-panel-heading"><h2>Current alerts</h2><button type="button" class="admin-text-button" data-admin-page="alerts">${alerts.length} total</button></div>
                    ${alerts.slice(0, 5).map(alert => this.renderAlertRow(alert)).join('') || '<p class="admin-muted">No current alerts.</p>'}
                </section>
            </div>
        `;
    },

    metric(label, value, tone = '') {
        return `<article class="admin-metric ${tone}"><span>${this.escape(label)}</span><strong>${this.escape(value)}</strong></article>`;
    },

    renderCompactSlots(slots) {
        if (!slots.length) return '<p class="admin-empty">No slots configured. Add a slot and connect its sensor.</p>';
        return `<div class="admin-compact-slots">${slots.map(slot => `
            <div class="admin-compact-slot">
                <strong>${this.escape(slot.id)}</strong>
                <span>Floor ${this.escape(slot.floor)} · ${this.escape(slot.zone)}</span>
                <span class="admin-status status-${this.escape(slot.status)}">${this.statusLabel(slot.status)}</span>
                ${slot.isDemo ? '<span class="admin-sample-badge">Sample</span>' : ''}
            </div>
        `).join('')}</div>`;
    },

    renderSlots() {
        const slots = this.pageData;
        return `
            <div class="admin-page-intro">
                <div><span class="public-eyebrow">SPACE CONFIGURATION</span><h2>Slots and zones</h2><p>Set each space’s zone, type, and ultrasonic distance threshold.</p></div>
            </div>
            <section class="admin-panel admin-create-panel">
                <h3>Add a parking space</h3>
                <form class="admin-inline-form" data-form="slot-create">
                    <label>Slot ID<input name="slotId" pattern="[ABC][0-9]{2}" placeholder="A01" required></label>
                    <label>Zone<input name="zone" value="General" maxlength="60" required></label>
                    <label>Type<select name="category"><option value="standard">Standard</option><option value="ev">EV charging</option><option value="accessible">Accessible</option></select></label>
                    <label>Threshold (cm)<input name="thresholdCm" type="number" min="2" max="400" step="0.5" value="80" required></label>
                    <button class="public-button public-button-primary" type="submit">Add space</button>
                </form>
            </section>
            <section class="admin-panel">
                <div class="admin-panel-heading"><h2>Configured spaces (${slots.length})</h2></div>
                ${slots.length ? slots.map(slot => this.renderSlotEditor(slot)).join('') : '<p class="admin-empty">No spaces are configured yet.</p>'}
            </section>
        `;
    },

    renderSlotEditor(slot) {
        return `
            <article class="admin-slot-editor">
                <div class="admin-slot-summary">
                    <strong>${this.escape(slot.id)}</strong>
                    ${slot.isDemo ? '<span class="admin-sample-badge">Sample · not reservable</span>' : ''}
                    <span class="admin-status status-${this.escape(slot.status)}">${slot.presentationStatus === 'unavailable' ? 'Unavailable' : this.statusLabel(slot.status)}</span>
                    <span>Floor ${this.escape(slot.floor)} · ${slot.distanceCm == null ? 'No distance report' : `${this.escape(slot.distanceCm)} cm`}</span>
                    <small>${slot.updatedAt ? `Last report ${this.escape(new Date(slot.updatedAt).toLocaleString())}` : 'Never reported'}</small>
                </div>
                <form class="admin-slot-form ${slot.isDemo ? 'has-presentation' : ''}" data-form="slot-update" data-slot-id="${this.escape(slot.id)}">
                    <label>Zone<input name="zone" value="${this.escape(slot.zone)}" maxlength="60" required></label>
                    <label>Type<select name="category">
                        <option value="standard" ${slot.category === 'standard' ? 'selected' : ''}>Standard</option>
                        <option value="ev" ${slot.category === 'ev' ? 'selected' : ''}>EV charging</option>
                        <option value="accessible" ${slot.category === 'accessible' ? 'selected' : ''}>Accessible</option>
                    </select></label>
                    <label>Threshold cm<input name="thresholdCm" type="number" min="2" max="400" step="0.5" value="${this.escape(slot.thresholdCm)}" required></label>
                    ${slot.isDemo ? `
                        <label>Presentation availability<select name="presentationStatus">
                            <option value="auto" ${slot.presentationStatus ? '' : 'selected'}>Use sample simulation</option>
                            <option value="available" ${slot.presentationStatus === 'available' ? 'selected' : ''}>Available</option>
                            <option value="unavailable" ${slot.presentationStatus === 'unavailable' ? 'selected' : ''}>Unavailable</option>
                        </select></label>
                    ` : ''}
                    <label class="admin-checkbox-label"><input name="active" type="checkbox" ${slot.active ? 'checked' : ''}> Active</label>
                    <button type="submit" class="public-button public-button-quiet">Save</button>
                </form>
            </article>
        `;
    },

    renderAlerts() {
        return `
            <div class="admin-page-intro"><div><span class="public-eyebrow">SYSTEM HEALTH</span><h2>Alerts</h2><p>These alerts are based on current sensor freshness and configured capacity thresholds.</p></div></div>
            <section class="admin-panel">
                ${this.pageData.length ? this.pageData.map(alert => this.renderAlertRow(alert, true)).join('') : '<p class="admin-empty">No current alerts.</p>'}
            </section>
        `;
    },

    renderAlertRow(alert, expanded = false) {
        return `<article class="admin-alert-row severity-${this.escape(alert.severity)}">
            <span class="admin-alert-mark">${alert.severity === 'critical' ? '!' : alert.severity === 'warning' ? '•' : 'i'}</span>
            <div><strong>${this.escape(alert.title)}</strong><p>${this.escape(alert.detail)}</p></div>
            ${expanded && alert.slotId ? `<span class="admin-alert-slot">${this.escape(alert.slotId)}</span>` : ''}
        </article>`;
    },

    renderAnalytics() {
        const { analytics, predictions } = this.pageData;
        const model = predictions.model || {};
        return `
            <div class="admin-page-intro"><div><span class="public-eyebrow">SENSOR & SAMPLE HISTORY</span><h2>Analytics & predictions</h2><p>Sample history is identified separately; forecasts use real sensor snapshots only.</p></div></div>
            <div class="admin-metric-grid admin-metric-grid-three">
                ${this.metric('Readings · 7 days', analytics.totalReadings)}
                ${this.metric('Real sensor readings', analytics.realReadings)}
                ${this.metric('Synthetic sample readings', analytics.syntheticReadings)}
                ${this.metric('Forecast status', model.status || 'collecting')}
                ${this.metric('History collected', `${model.daysCovered || 0} / ${model.minimumDays || 7} days`)}
            </div>
            <section class="admin-panel">
                <div class="admin-panel-heading"><h2>Daily activity · last 7 days</h2></div>
                <div id="adminOccupancyChart" class="admin-chart"></div>
                ${analytics.totalReadings ? `<p class="admin-muted">This chart includes ${this.escape(analytics.syntheticReadings)} generated sample readings and ${this.escape(analytics.realReadings)} live sensor readings.</p>` : '<p class="admin-empty">No sensor history yet. Keep the ESP32 connected to collect readings.</p>'}
            </section>
            <section class="admin-panel admin-prediction-panel">
                <div class="admin-panel-heading"><h2>Six-hour occupancy forecast</h2><span class="admin-status">${this.escape(model.status || 'collecting')}</span></div>
                ${model.forecasts?.length ? `
                    <div id="adminPredictionChart" class="admin-chart"></div>
                    <p class="admin-muted">Forecast generated from ${this.escape(model.trainingSamples || 0)} historical samples. Validation MAE: ${model.validationMae == null ? 'not available' : `${this.escape(model.validationMae)}%`}.</p>
                ` : `<p class="admin-empty">Forecasts appear after the model has enough recent sensor history (at least ${this.escape(model.minimumDays || 7)} days).</p>`}
            </section>
        `;
    },

    renderCharts() {
        const { analytics, predictions } = this.pageData;
        const occupancyChart = document.getElementById('adminOccupancyChart');
        const daily = analytics.daily.filter(day => day.occupancyPct !== null);
        if (occupancyChart && daily.length) {
            Charts.createLineChart(occupancyChart, daily.map(day => ({
                label: day.date.slice(5),
                value: day.occupancyPct,
            })), { color: 'var(--primary)', height: 260 });
        }
        const predictionChart = document.getElementById('adminPredictionChart');
        if (predictionChart && predictions.model?.forecasts?.length) {
            Charts.createLineChart(predictionChart, predictions.model.forecasts.map(item => ({
                label: new Date(item.at).toLocaleTimeString([], { hour: 'numeric' }),
                value: item.occupancy,
            })), { color: 'var(--info)', height: 260 });
        }
    },

    renderBookings() {
        const bookings = this.pageData;
        return `
            <div class="admin-page-intro"><div><span class="public-eyebrow">CUSTOMER BOOKINGS</span><h2>Reservations</h2><p>Review and cancel active reservations.</p></div></div>
            <section class="admin-panel admin-table-wrap">
                ${bookings.length ? `<table class="admin-table"><thead><tr><th>Customer</th><th>Space</th><th>Vehicle</th><th>Duration</th><th>Status</th><th>Ends</th><th></th></tr></thead><tbody>
                    ${bookings.map(booking => `<tr>
                        <td><strong>${this.escape(booking.username)}</strong><small>${this.escape(booking.email)}</small></td>
                        <td>${this.escape(booking.slotId)}</td><td>${this.escape(booking.vehicle)}</td>
                        <td>${this.escape(booking.durationHours)} h</td>
                        <td><span class="admin-status status-${this.escape(booking.status)}">${this.escape(booking.status)}</span></td>
                        <td>${this.escape(new Date(booking.endsAt).toLocaleString())}</td>
                        <td>${booking.status === 'active' ? `<button type="button" class="admin-text-button danger" data-cancel-booking="${booking.id}">Cancel</button>` : ''}</td>
                    </tr>`).join('')}
                </tbody></table>` : '<p class="admin-empty">There are no reservations yet.</p>'}
            </section>
        `;
    },

    renderUsers() {
        return `
            <div class="admin-page-intro"><div><span class="public-eyebrow">ACCOUNT MANAGEMENT</span><h2>Users</h2><p>Registered accounts and their reservation totals. Passwords are never shown.</p></div></div>
            <section class="admin-panel admin-table-wrap">
                ${this.pageData.length ? `<table class="admin-table"><thead><tr><th>Username</th><th>Email</th><th>Joined</th><th>Reservations</th><th>Access</th><th></th></tr></thead><tbody>
                    ${this.pageData.map(user => `<tr>
                        <td><strong>${this.escape(user.username)}</strong></td><td>${this.escape(user.email)}</td>
                        <td>${this.escape(new Date(user.createdAt).toLocaleDateString())}</td>
                        <td>${this.escape(user.reservationCount)}</td>
                        <td><span class="admin-status ${user.active ? 'status-available' : 'status-unknown'}">${user.active ? 'Active' : 'Disabled'}</span></td>
                        <td>${user.role === 'user' ? `<button type="button" class="admin-text-button ${user.active ? 'danger' : ''}" data-user-id="${user.id}" data-user-active="${!user.active}">${user.active ? 'Disable' : 'Enable'}</button>` : '<span class="admin-muted">Admin</span>'}</td>
                    </tr>`).join('')}
                </tbody></table>` : '<p class="admin-empty">No accounts have registered yet.</p>'}
            </section>
        `;
    },

    renderSettings() {
        const settings = this.pageData;
        return `
            <div class="admin-page-intro"><div><span class="public-eyebrow">PUBLIC FACILITY DETAILS</span><h2>Facility settings</h2><p>These details are shown on the public parking dashboard. Changes are saved to the server database.</p></div></div>
            <section class="admin-panel admin-settings-panel">
                <form class="admin-settings-form" data-form="settings">
                    <label>Facility name<input name="siteName" value="${this.escape(settings.siteName)}" maxlength="80" required></label>
                    <label>Address<input name="siteAddress" value="${this.escape(settings.siteAddress)}" maxlength="240" placeholder="Street, city" ></label>
                    <label>Opening hours<input name="openingHours" value="${this.escape(settings.openingHours)}" maxlength="120" required></label>
                    <label>Hourly rate<input name="hourlyRate" type="number" min="0" max="10000" step="0.01" value="${this.escape(settings.hourlyRate)}" required></label>
                    <label>High occupancy alert at (%)<input name="occupancyAlertPct" type="number" min="1" max="100" step="1" value="${this.escape(settings.occupancyAlertPct)}" required></label>
                    <button type="submit" class="public-button public-button-primary">Save facility settings</button>
                </form>
                <p class="admin-help">Sensor distance thresholds are configured per slot under Slots & zones. The ESP32 sends distance readings; the server applies the saved threshold.</p>
            </section>
        `;
    },

    statusLabel(status) {
        return ({
            available: 'Available',
            occupied: 'Occupied',
            reserved: 'Reserved',
            unknown: 'Sensor offline',
        })[status] || status;
    },

    escape(value) {
        return String(value ?? '').replace(/[&<>"']/g, character => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#39;',
        })[character]);
    },

    async handleClick(event) {
        const nav = event.target.closest('[data-admin-page]');
        if (nav) {
            await this.loadPage(nav.dataset.adminPage);
            return;
        }
        const action = event.target.closest('[data-action]')?.dataset.action;
        if (action === 'refresh') {
            await this.loadPage(this.page);
        } else if (action === 'logout') {
            try {
                await this.request('/api/auth/logout', { method: 'POST' });
            } finally {
                this.user = null;
                if (this.refreshTimer) window.clearInterval(this.refreshTimer);
                this.renderLogin();
            }
        }

        const cancel = event.target.closest('[data-cancel-booking]');
        if (cancel) {
            try {
                await this.request(`/api/bookings/${encodeURIComponent(cancel.dataset.cancelBooking)}/cancel`, { method: 'POST' });
                this.toast('Reservation cancelled.', 'success');
                await this.loadPage('bookings');
            } catch (error) {
                this.toast(error.message, 'error');
            }
        }
        const userButton = event.target.closest('[data-user-id]');
        if (userButton) {
            try {
                await this.request(`/api/admin/users/${encodeURIComponent(userButton.dataset.userId)}`, {
                    method: 'PATCH',
                    body: JSON.stringify({ active: userButton.dataset.userActive === 'true' }),
                });
                this.toast('User access updated.', 'success');
                await this.loadPage('users');
            } catch (error) {
                this.toast(error.message, 'error');
            }
        }
    },

    async handleSubmit(event) {
        const form = event.target.closest('form[data-form]');
        if (!form) return;
        event.preventDefault();
        const values = Object.fromEntries(new FormData(form));
        try {
            if (form.dataset.form === 'admin-login') {
                const user = await this.request('/api/auth/login', {
                    method: 'POST',
                    body: JSON.stringify(values),
                });
                if (user.role !== 'admin') {
                    await this.request('/api/auth/logout', { method: 'POST' });
                    this.renderLogin('Administrator access required.');
                    return;
                }
                this.user = user;
                this.renderShell();
                await this.loadPage('overview');
                this.refreshTimer = window.setInterval(() => {
                    if (this.page === 'overview') void this.loadPage('overview', false);
                }, 15000);
            } else if (form.dataset.form === 'slot-create') {
                await this.request('/api/admin/slots', {
                    method: 'POST',
                    body: JSON.stringify({
                        ...values,
                        slotId: String(values.slotId).toUpperCase(),
                        thresholdCm: Number(values.thresholdCm),
                        active: true,
                    }),
                });
                this.toast('Parking space added.', 'success');
                await this.loadPage('slots');
            } else if (form.dataset.form === 'slot-update') {
                await this.request(`/api/admin/slots/${encodeURIComponent(form.dataset.slotId)}`, {
                    method: 'PUT',
                    body: JSON.stringify({
                        ...values,
                        thresholdCm: Number(values.thresholdCm),
                        active: form.elements.active.checked,
                    }),
                });
                this.toast('Slot configuration saved.', 'success');
                await this.loadPage('slots');
            } else if (form.dataset.form === 'settings') {
                await this.request('/api/admin/settings', {
                    method: 'PUT',
                    body: JSON.stringify({
                        ...values,
                        hourlyRate: Number(values.hourlyRate),
                        occupancyAlertPct: Number(values.occupancyAlertPct),
                    }),
                });
                this.toast('Facility settings saved.', 'success');
                await this.loadPage('settings');
            }
        } catch (error) {
            if (form.dataset.form === 'admin-login') {
                this.renderLogin(error.message);
            } else {
                this.toast(error.message, 'error');
            }
        }
    },

    toast(message, type = 'info') {
        const container = document.getElementById('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = `toast ${type}`;
        toast.textContent = message;
        container.appendChild(toast);
        window.setTimeout(() => toast.remove(), 4500);
    },
};

document.addEventListener('DOMContentLoaded', () => void AdminApp.init());
