function formatApiError(detail, status) {
    if (typeof detail === 'string') return detail;

    if (Array.isArray(detail)) {
        const messages = detail
            .filter(item => item && typeof item === 'object' && typeof item.msg === 'string')
            .map(item => {
                const location = Array.isArray(item.loc)
                    ? item.loc.filter(part => part !== 'body').join('.')
                    : '';
                return location ? `${location}: ${item.msg}` : item.msg;
            });
        if (messages.length) return messages.join(' ');
    } else if (detail && typeof detail === 'object') {
        if (typeof detail.message === 'string') return detail.message;
        if (typeof detail.msg === 'string') return detail.msg;
    }

    return `Request failed (${status}).`;
}

const UserPortalPage = {
    root: null,
    headerActions: null,
    user: null,
    config: {
        googleEnabled: false,
        facility: {
            siteName: 'SmartPark',
            siteAddress: '',
            openingHours: 'Open 24 hours',
            hourlyRate: 0,
        },
    },
    slots: [],
    bookings: [],
    selectedSlotId: null,
    authMode: 'login',
    search: '',
    floorFilter: 'all',
    categoryFilter: 'all',
    lastError: '',
    refreshTimer: null,
    predictions: null,
    predictionError: '',
    predictionLoading: false,
    predictionsFetchedAt: 0,
    presentationDemo: null,

    async init() {
        this.root = document.getElementById('userPortalRoot');
        this.headerActions = document.getElementById('publicHeaderActions');
        if (!this.root || !this.headerActions) return;

        this.root.addEventListener('click', event => void this.handleClick(event));
        this.root.addEventListener('submit', event => void this.handleSubmit(event));
        this.root.addEventListener('change', event => this.handleChange(event));
        this.root.addEventListener('input', event => this.handleInput(event));
        this.headerActions.addEventListener('click', event => void this.handleClick(event));
        await this.refreshData();
        this.refreshTimer = window.setInterval(() => void this.refreshData(), 10000);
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
            throw new Error(formatApiError(body.detail, response.status));
        }
        return body;
    },

    async refreshData() {
        this.lastError = '';
        try {
            const [config, slots, userResponse] = await Promise.all([
                this.request('/api/public/config'),
                this.request('/api/slots'),
                fetch('/api/auth/me', { credentials: 'same-origin', cache: 'no-store' }),
            ]);
            this.config = config;
            this.slots = Array.isArray(slots) ? slots : [];
            if (userResponse.ok) {
                this.user = await userResponse.json();
                this.bookings = await this.request('/api/bookings');
            } else if (userResponse.status === 401) {
                this.user = null;
                this.bookings = [];
            } else {
                const error = await userResponse.json();
                throw new Error(error.detail || `Account check failed (${userResponse.status}).`);
            }
        } catch (error) {
            this.lastError = error.message || 'Could not load live parking data.';
        }
        await this.refreshPredictionData();
        if (!this.slots.some(slot => slot.id === this.selectedSlotId && !slot.isDemo && slot.status === 'available')) {
            this.selectedSlotId = this.slots.find(slot => !slot.isDemo && slot.status === 'available')?.id || null;
        }
        this.render();
    },

    async refreshPredictionData(force = false) {
        if (this.predictionLoading || (!force && Date.now() - this.predictionsFetchedAt < 60000)) return;
        this.predictionLoading = true;
        try {
            this.predictions = await this.request('/api/predictions', { cache: 'no-store' });
            this.predictionError = '';
        } catch (error) {
            this.predictionError = error.message || 'Could not load prediction data.';
        } finally {
            this.predictionLoading = false;
            this.predictionsFetchedAt = Date.now();
        }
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

    formatDate(value) {
        const date = new Date(value);
        return Number.isNaN(date.getTime()) ? 'Unknown time' : date.toLocaleString();
    },

    getCounts() {
        return this.slots.reduce((counts, slot) => {
            counts[slot.status] = (counts[slot.status] || 0) + 1;
            return counts;
        }, { available: 0, occupied: 0, reserved: 0, unknown: 0 });
    },

    getVisibleSlots() {
        const query = this.search.trim().toLowerCase();
        return this.slots.filter(slot =>
            (this.floorFilter === 'all' || slot.floor === this.floorFilter) &&
            (this.categoryFilter === 'all' || slot.category === this.categoryFilter) &&
            (!query || `${slot.id} ${slot.zone} ${slot.category}`.toLowerCase().includes(query))
        );
    },

    render() {
        const previousAuthForm = !this.user
            ? this.root.querySelector(`form[data-form="${this.authMode}"]`)
            : null;
        const previousAuthValues = previousAuthForm
            ? Object.fromEntries(new FormData(previousAuthForm))
            : null;
        const focusedAuthField = previousAuthForm?.contains(document.activeElement)
            ? document.activeElement.name
            : null;
        const facility = this.config.facility || {};
        const siteName = this.escape(facility.siteName || 'SmartPark');
        const counts = this.getCounts();
        const hasSamples = this.slots.some(slot => slot.isDemo);
        document.getElementById('publicSiteName').textContent = facility.siteName || 'SmartPark';
        document.title = `${facility.siteName || 'SmartPark'} · Find parking`;
        this.headerActions.innerHTML = this.user
            ? `<span class="public-user-name">${this.escape(this.user.username)}</span>
               <button type="button" class="public-button public-button-quiet" data-action="logout">Sign out</button>`
            : `<button type="button" class="public-button public-button-quiet" data-auth-mode="login">Sign in</button>
               <button type="button" class="public-button public-button-primary" data-auth-mode="register">Create account</button>`;

        this.root.innerHTML = `
            ${this.lastError ? `
                <div class="public-connection-alert" role="status">
                    <strong>Live parking data unavailable</strong>
                    <span>${this.escape(this.lastError)}</span>
                    <button type="button" data-action="refresh">Retry</button>
                </div>
            ` : ''}
            <section class="public-welcome">
                <div>
                    <span class="public-eyebrow">PARKING, WITHOUT THE GUESSWORK</span>
                    <h1>Find your space at ${siteName}</h1>
                    <p>Check live availability and reserve an open space before you arrive.</p>
                </div>
                <button type="button" class="public-button public-button-quiet" data-action="refresh">
                    Refresh availability
                </button>
            </section>

            <section class="public-stats" aria-label="Current parking availability">
                <article class="public-stat-card">
                    <span>${hasSamples ? 'Available · samples included' : 'Available now'}</span><strong>${counts.available}</strong>
                </article>
                <article class="public-stat-card">
                    <span>${hasSamples ? 'Occupied · samples included' : 'Occupied'}</span><strong>${counts.occupied}</strong>
                </article>
                <article class="public-stat-card">
                    <span>Reserved</span><strong>${counts.reserved}</strong>
                </article>
                <article class="public-stat-card">
                    <span>Awaiting sensor</span><strong>${counts.unknown}</strong>
                </article>
            </section>

            <div class="public-dashboard-grid">
                <section class="public-panel public-parking-panel">
                    <div class="public-panel-heading">
                        <div>
                            <span class="public-eyebrow">LIVE PARKING</span>
                            <h2>Choose a space</h2>
                        </div>
                        <span class="public-updated">Auto-refreshes every 10 seconds</span>
                    </div>
                    <div class="public-filters">
                        <label>
                            <span class="sr-only">Search slots</span>
                            <input id="publicSlotSearch" type="search" placeholder="Search slot or zone" value="${this.escape(this.search)}">
                        </label>
                        <label>
                            <span class="sr-only">Filter by floor</span>
                            <select id="publicFloorFilter">
                                <option value="all">All floors</option>
                                ${['A', 'B', 'C'].map(floor => `<option value="${floor}" ${this.floorFilter === floor ? 'selected' : ''}>Floor ${floor}</option>`).join('')}
                            </select>
                        </label>
                        <label>
                            <span class="sr-only">Filter by space type</span>
                            <select id="publicCategoryFilter">
                                <option value="all">All space types</option>
                                <option value="standard" ${this.categoryFilter === 'standard' ? 'selected' : ''}>Standard</option>
                                <option value="ev" ${this.categoryFilter === 'ev' ? 'selected' : ''}>EV charging</option>
                                <option value="accessible" ${this.categoryFilter === 'accessible' ? 'selected' : ''}>Accessible</option>
                            </select>
                        </label>
                    </div>
                    <div id="publicSlotGrid" class="public-slot-grid">
                        ${this.renderSlots()}
                    </div>
                </section>

                <aside class="public-side-column">
                    ${this.user ? this.renderBookingForm() : this.renderAuthCard()}
                    <section class="public-panel public-facility-panel">
                        <span class="public-eyebrow">FACILITY INFORMATION</span>
                        <h2>${siteName}</h2>
                        <dl>
                            <div><dt>Address</dt><dd>${this.escape(facility.siteAddress || 'Address not set yet')}</dd></div>
                            <div><dt>Hours</dt><dd>${this.escape(facility.openingHours || 'Open 24 hours')}</dd></div>
                            <div><dt>Rate</dt><dd>${Number(facility.hourlyRate) > 0 ? `${this.escape(facility.hourlyRate)} per hour` : 'Contact facility for pricing'}</dd></div>
                        </dl>
                    </section>
                </aside>
            </div>

            ${this.renderInsights()}
            ${this.user ? this.renderBookings() : ''}
            <p class="public-data-note">${hasSamples ? '<strong>Sample spaces are illustrative only and cannot be reserved.</strong> ' : ''}Bookable availability is based on the latest real sensor reading. A space is not reserved until your booking is confirmed.</p>
        `;
        if (previousAuthValues && !this.user) {
            const authForm = this.root.querySelector(`form[data-form="${this.authMode}"]`);
            if (authForm) {
                for (const [name, value] of Object.entries(previousAuthValues)) {
                    const field = authForm.elements.namedItem(name);
                    if (field) field.value = value;
                }
                if (focusedAuthField) {
                    authForm.elements.namedItem(focusedAuthField)?.focus({ preventScroll: true });
                }
            }
        }
        this.renderPredictionCharts();
    },

    renderInsights() {
        const result = this.predictions;
        const model = result?.model;
        const ready = result?.status === 'ready' && model?.forecasts?.length;
        const demo = !ready && !this.predictionError && result ? this.getPresentationDemo() : null;
        const weeklyDays = result?.weeklyAverage?.days || [];
        const weeklyHasData = weeklyDays.some(day => day.averageBusyPct !== null);
        const showWeeklyDemo = Boolean(demo && !weeklyHasData);
        const statusContent = this.predictionError
            ? `<div class="public-insight-empty" role="alert">
                    <strong>Prediction data unavailable</strong>
                    <p>${this.escape(this.predictionError)}</p>
                    <button type="button" class="public-button public-button-quiet" data-action="refresh-predictions">Try again</button>
                </div>`
            : ready
                ? `<div class="public-current-forecast">
                        <div><span>Current availability</span><strong>${this.escape(result.current.availableSlots)} spaces</strong></div>
                        <div><span>Current occupancy</span><strong>${this.escape(result.current.occupancy)}%</strong></div>
                    </div>
                    <div id="publicForecastChart" class="public-forecast-chart"></div>
                    <div class="public-forecast-list">
                        ${model.forecasts.map(item => `
                            <article>
                                <span>${this.formatHour(item.at)}</span>
                                <strong>${this.escape(item.availableSlots)} free</strong>
                                <small>${this.escape(item.occupancy)}% busy</small>
                            </article>
                        `).join('')}
                    </div>
                    <p class="public-insight-footnote">Six-hour estimate from real sensor snapshots using ${this.escape(model.name)}. Forecasts are estimates, not guarantees.</p>`
                : demo
                    ? `<div class="public-current-forecast">
                            <div><span>Simulated current availability</span><strong>${demo.current.availableSlots} spaces</strong></div>
                            <div><span>Simulated occupancy</span><strong>${demo.current.occupancy}%</strong></div>
                        </div>
                        <div id="publicForecastChart" class="public-forecast-chart"></div>
                        <div class="public-forecast-list">
                            ${demo.forecasts.map(item => `
                                <article>
                                    <span>${this.formatHour(item.at)}</span>
                                    <strong>${item.availableSlots} free</strong>
                                    <small>${item.occupancy}% busy</small>
                                </article>
                            `).join('')}
                        </div>
                        <p class="public-insight-footnote">Presentation-only simulated values, randomly generated for display. This is not a live sensor reading or an ML prediction.</p>`
                : `<div class="public-insight-empty">
                        <span class="public-insight-status">${this.predictionLoading ? 'Checking model…' : this.predictionStatusText(result?.status)}</span>
                        <strong>${this.predictionStatusTitle(result?.status)}</strong>
                        <p>${this.predictionStatusDescription(result?.status, model)}</p>
                        ${result?.current ? `<p class="public-insight-current">${this.escape(result.current.availableSlots)} available · ${this.escape(result.current.occupancy)}% occupied right now</p>` : ''}
                        ${result?.latestReadingAt ? `<small>Last real sensor report: ${this.formatDate(result.latestReadingAt)}</small>` : ''}
                        ${result?.status === 'collecting' && model ? `
                            <div class="public-prediction-progress"><span style="width:${Math.min(100, model.daysCovered / model.minimumDays * 100)}%"></span></div>
                            <small>${this.escape(model.daysCovered)} of ${this.escape(model.minimumDays)} days collected</small>
                        ` : ''}
                    </div>`;
        return `
            <section class="public-insights" aria-label="Availability predictions and weekly busyness">
                <div class="public-insights-heading">
                    <div><span class="public-eyebrow">PLAN AHEAD</span><h2>Availability outlook</h2></div>
                    <button type="button" class="public-button public-button-quiet" data-action="refresh-predictions" ${this.predictionLoading ? 'disabled' : ''}>Refresh forecast</button>
                </div>
                <div class="public-insights-grid">
                    <section class="public-panel public-prediction-panel">
                        <div class="public-panel-heading">
                            <div><span class="public-eyebrow">${demo ? 'PRESENTATION DEMO · SIMULATED' : 'MACHINE-LEARNING FORECAST'}</span><h3>Next six hours</h3></div>
                            <span class="public-updated">${this.escape(demo ? 'Not a live prediction' : model?.name || 'Ridge regression')}</span>
                        </div>
                        ${statusContent}
                    </section>
                    <section class="public-panel public-weekly-panel">
                        <div class="public-panel-heading">
                            <div><span class="public-eyebrow">${showWeeklyDemo ? 'PRESENTATION DEMO · SIMULATED' : 'REAL SENSOR HISTORY · LAST 4 WEEKS'}</span><h3>Average busyness by weekday</h3></div>
                        </div>
                        ${this.renderWeeklyAverage(showWeeklyDemo ? demo.weeklyDays : weeklyDays, weeklyHasData, showWeeklyDemo)}
                    </section>
                </div>
            </section>
        `;
    },

    getPresentationDemo() {
        if (this.presentationDemo) return this.presentationDemo;
        const totalSlots = Math.max(this.slots.length, 1);
        const now = new Date();
        const currentOccupancy = Math.round(35 + Math.random() * 35);
        let occupancy = currentOccupancy;
        const forecasts = Array.from({ length: 6 }, (_, index) => {
            occupancy = Math.max(15, Math.min(90, occupancy + Math.round(Math.random() * 12 - 6)));
            const at = new Date(now.getTime() + (index + 1) * 60 * 60 * 1000);
            return {
                at: at.toISOString(),
                occupancy,
                availableSlots: Math.round(totalSlots * (100 - occupancy) / 100),
            };
        });
        this.presentationDemo = {
            current: {
                occupancy: currentOccupancy,
                availableSlots: Math.round(totalSlots * (100 - currentOccupancy) / 100),
            },
            forecasts,
            weeklyDays: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((day, dayIndex) => ({
                day,
                dayIndex,
                averageBusyPct: Math.round(25 + Math.random() * 60),
                averageAvailablePct: null,
                sampleCount: 0,
                daysObserved: 0,
            })),
        };
        return this.presentationDemo;
    },

    predictionStatusText(status) {
        return ({
            waiting_for_sensors: 'Waiting for real sensor data',
            sensor_stale: 'Sensor data is stale',
            collecting: 'Learning from live parking data',
        })[status] || 'Preparing model status';
    },

    predictionStatusTitle(status) {
        return ({
            waiting_for_sensors: 'Waiting for the first live sensor reading',
            sensor_stale: 'Forecast paused until the sensor reconnects',
            collecting: 'Building a reliable occupancy history',
        })[status] || 'Forecast is not ready yet';
    },

    predictionStatusDescription(status, model) {
        if (status === 'sensor_stale') {
            return 'The model only uses fresh readings from real sensors. Sample spaces are never used to generate forecasts.';
        }
        if (status === 'collecting') {
            return `The model needs at least ${model?.minimumDays || 7} days of real sensor snapshots. Sample history is excluded.`;
        }
        return 'Connect the ESP32 and send real readings to A01. Forecasts will appear after enough genuine occupancy history is collected.';
    },

    renderWeeklyAverage(days, hasData, isDemo = false) {
        const weeklyDays = days.length ? days : ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((day, dayIndex) => ({
            day,
            dayIndex,
            averageBusyPct: null,
            averageAvailablePct: null,
            sampleCount: 0,
            daysObserved: 0,
        }));
        return `
            <div class="public-weekly-chart" role="img" aria-label="${isDemo ? 'Simulated presentation values for average busyness by weekday' : 'Average parking busyness for each weekday based on real sensor history'}">
                ${weeklyDays.map(day => {
                    const value = day.averageBusyPct;
                    return `
                        <div class="public-weekly-day" title="${this.escape(day.day)}: ${value === null ? 'No sensor history' : isDemo ? `Simulated ${this.escape(value)}% busy` : `${this.escape(value)}% busy across ${this.escape(day.daysObserved)} days`}">
                            <div class="public-weekly-track"><span class="${value === null ? 'no-data' : ''}" style="height:${value === null ? 0 : Math.max(value, 3)}%"></span></div>
                            <strong>${value === null ? '—' : `${this.escape(value)}%`}</strong>
                            <span>${this.escape(day.day)}</span>
                        </div>
                    `;
                }).join('')}
            </div>
            <p class="public-insight-footnote">${isDemo
                ? 'Randomly generated presentation values only; not measured from sensor history.'
                : hasData
                ? 'Bars show average occupied capacity; — means no real sensor snapshots were recorded for that weekday.'
                : 'No real occupancy snapshots yet. The graph will fill as the physical sensor records data; sample readings are excluded.'}</p>
        `;
    },

    renderPredictionCharts() {
        const chart = document.getElementById('publicForecastChart');
        const forecasts = this.predictions?.status === 'ready'
            ? this.predictions.model?.forecasts || []
            : !this.predictionError && this.predictions
                ? this.getPresentationDemo().forecasts
                : [];
        if (!chart || !forecasts.length || typeof Charts === 'undefined') return;
        Charts.createLineChart(chart, forecasts.map(item => ({
            label: this.formatHour(item.at),
            value: 100 - item.occupancy,
        })), { color: 'var(--success)', height: 190 });
    },

    formatHour(value) {
        const date = new Date(value);
        return Number.isNaN(date.getTime())
            ? '—'
            : date.toLocaleTimeString([], { hour: 'numeric' });
    },

    renderSlots() {
        const slots = this.getVisibleSlots();
        if (!slots.length) {
            return `<div class="public-empty-state">
                <strong>${this.slots.length ? 'No spaces match these filters' : 'No live spaces are reporting yet'}</strong>
                <p>${this.slots.length ? 'Change a filter or search term.' : 'Availability will appear when the facility sensors are configured and online.'}</p>
            </div>`;
        }
        const labels = {
            available: 'Available',
            occupied: 'Occupied',
            reserved: 'Reserved',
            unknown: 'Sensor offline',
        };
        return slots.map(slot => `
            <article class="public-slot-card status-${this.escape(slot.status)} ${slot.id === this.selectedSlotId ? 'selected' : ''}">
                <div class="public-slot-card-top">
                    <span class="public-slot-id">${this.escape(slot.id)}</span>
                    <span class="public-slot-state">${labels[slot.status] || 'Unknown'}</span>
                </div>
                ${slot.isDemo ? '<span class="public-sample-badge">Sample · not reservable</span>' : ''}
                <span class="public-slot-meta">Floor ${this.escape(slot.floor)} · ${this.escape(slot.zone || 'General')}</span>
                <span class="public-slot-category">${slot.category === 'ev' ? 'EV charging' : slot.category === 'accessible' ? 'Accessible' : 'Standard'}</span>
                <button type="button" class="public-slot-action" data-select-slot="${this.escape(slot.id)}"
                    ${slot.isDemo || slot.status !== 'available' ? 'disabled' : ''}>
                    ${slot.isDemo ? 'Sample only' : this.user ? (slot.status === 'available' ? 'Select space' : labels[slot.status]) : 'Sign in to reserve'}
                </button>
            </article>
        `).join('');
    },

    renderAuthCard() {
        return `
            <section class="public-panel public-auth-panel">
                <div class="public-panel-heading">
                    <div>
                        <span class="public-eyebrow">${this.authMode === 'login' ? 'YOUR ACCOUNT' : 'GET STARTED'}</span>
                        <h2>${this.authMode === 'login' ? 'Sign in' : 'Create your account'}</h2>
                    </div>
                </div>
                <div class="public-auth-switch">
                    <button type="button" data-auth-mode="login" class="${this.authMode === 'login' ? 'active' : ''}">Sign in</button>
                    <button type="button" data-auth-mode="register" class="${this.authMode === 'register' ? 'active' : ''}">Register</button>
                </div>
                <form class="public-form" data-form="${this.authMode}">
                    ${this.authMode === 'register' ? `
                        <label for="registerUsername">Username</label>
                        <input id="registerUsername" name="username" autocomplete="username" minlength="3" maxlength="30" pattern="[A-Za-z0-9._\\x2d]{3,30}" required>
                        <label for="registerEmail">Email address</label>
                        <input id="registerEmail" name="email" type="email" autocomplete="email" maxlength="254" required>
                    ` : `
                        <label for="loginIdentifier">Username or email</label>
                        <input id="loginIdentifier" name="identifier" autocomplete="username" required>
                    `}
                    <label for="accountPassword">Password</label>
                    <input id="accountPassword" name="password" type="password" autocomplete="${this.authMode === 'login' ? 'current-password' : 'new-password'}" minlength="${this.authMode === 'register' ? 12 : 1}" maxlength="128" required>
                    <button type="submit" class="public-button public-button-primary public-submit">
                        ${this.authMode === 'login' ? 'Sign in to reserve' : 'Create account'}
                    </button>
                </form>
                <div class="public-auth-divider"><span>or</span></div>
                <button type="button" class="public-button public-button-google" data-action="google" ${this.config.googleEnabled ? '' : 'disabled'}>
                    <span aria-hidden="true">G</span> Continue with Google
                </button>
                ${!this.config.googleEnabled ? '<p class="public-help-text">Google sign-in will be available after the site owner configures Google OAuth.</p>' : ''}
                <p class="public-help-text">Passwords are stored as salted hashes. Use at least 12 characters.</p>
            </section>
        `;
    },

    renderBookingForm() {
        const slot = this.slots.find(item => item.id === this.selectedSlotId && !item.isDemo && item.status === 'available');
        return `
            <section class="public-panel public-booking-panel">
                <span class="public-eyebrow">RESERVE A SPACE</span>
                <h2>${slot ? `Slot ${this.escape(slot.id)}` : 'Select an available space'}</h2>
                ${slot ? `
                    <form class="public-form" data-form="booking">
                        <input type="hidden" name="slotId" value="${this.escape(slot.id)}">
                        <label for="bookingDuration">Stay duration</label>
                        <select id="bookingDuration" name="durationHours" required>
                            <option value="1">1 hour</option>
                            <option value="2">2 hours</option>
                            <option value="4">4 hours</option>
                            <option value="8">8 hours</option>
                        </select>
                        <label for="bookingVehicle">Vehicle plate</label>
                        <input id="bookingVehicle" name="vehicle" maxlength="12" pattern="[A-Za-z0-9 \\x2d]{2,12}" placeholder="e.g. ABC 1234" required>
                        <button type="submit" class="public-button public-button-primary public-submit">Confirm reservation</button>
                    </form>
                    <p class="public-help-text">Your reservation starts now and lasts for the selected duration.</p>
                ` : '<p class="public-help-text">Select one of the available spaces to continue. Only spaces with fresh sensor readings can be reserved.</p>'}
            </section>
        `;
    },

    renderBookings() {
        return `
            <section class="public-panel public-my-bookings">
                <div class="public-panel-heading">
                    <div><span class="public-eyebrow">YOUR ACCOUNT</span><h2>My reservations</h2></div>
                    <span class="public-updated">${this.bookings.length} total</span>
                </div>
                ${this.bookings.length ? `
                    <div class="public-booking-list">
                        ${this.bookings.map(booking => `
                            <article class="public-booking-row">
                                <div>
                                    <strong>Slot ${this.escape(booking.slotId)} · ${this.escape(booking.vehicle)}</strong>
                                    <span>${booking.durationHours} ${booking.durationHours === 1 ? 'hour' : 'hours'} · ${this.escape(booking.status)}</span>
                                    <small>${this.formatDate(booking.startsAt)}${booking.status === 'active' ? ` – ends ${this.formatDate(booking.endsAt)}` : ''}</small>
                                </div>
                                ${booking.status === 'active' ? `<button type="button" class="public-button public-button-quiet" data-cancel-booking="${booking.id}">Cancel</button>` : ''}
                            </article>
                        `).join('')}
                    </div>
                ` : '<div class="public-empty-state"><strong>No reservations yet</strong><p>Your confirmed bookings will appear here.</p></div>'}
            </section>
        `;
    },

    async handleClick(event) {
        const authButton = event.target.closest('[data-auth-mode]');
        if (authButton) {
            this.authMode = authButton.dataset.authMode;
            this.render();
            return;
        }
        const selectButton = event.target.closest('[data-select-slot]');
        if (selectButton) {
            this.selectedSlotId = selectButton.dataset.selectSlot;
            this.render();
            return;
        }
        const cancelButton = event.target.closest('[data-cancel-booking]');
        if (cancelButton) {
            try {
                await this.request(`/api/bookings/${encodeURIComponent(cancelButton.dataset.cancelBooking)}/cancel`, { method: 'POST' });
                this.showToast('Reservation cancelled.', 'success');
                await this.refreshData();
            } catch (error) {
                this.showToast(error.message, 'error');
            }
            return;
        }

        const action = event.target.closest('[data-action]')?.dataset.action;
        if (action === 'refresh') {
            await this.refreshData();
        } else if (action === 'refresh-predictions') {
            await this.refreshPredictionData(true);
            this.render();
        } else if (action === 'logout') {
            try {
                await this.request('/api/auth/logout', { method: 'POST' });
                this.user = null;
                this.bookings = [];
                this.showToast('You have signed out.', 'success');
                this.render();
            } catch (error) {
                this.showToast(error.message, 'error');
            }
        } else if (action === 'google' && this.config.googleEnabled) {
            window.location.assign('/auth/google');
        }
    },

    async handleSubmit(event) {
        const form = event.target.closest('form[data-form]');
        if (!form) return;
        event.preventDefault();
        const data = Object.fromEntries(new FormData(form));
        try {
            if (form.dataset.form === 'login') {
                this.user = await this.request('/api/auth/login', {
                    method: 'POST',
                    body: JSON.stringify(data),
                });
                this.showToast('Welcome back.', 'success');
            } else if (form.dataset.form === 'register') {
                this.user = await this.request('/api/auth/register', {
                    method: 'POST',
                    body: JSON.stringify(data),
                });
                this.showToast('Your account is ready.', 'success');
            } else if (form.dataset.form === 'booking') {
                const booking = await this.request('/api/bookings', {
                    method: 'POST',
                    body: JSON.stringify({
                        slotId: data.slotId,
                        durationHours: Number(data.durationHours),
                        vehicle: data.vehicle,
                    }),
                });
                this.selectedSlotId = null;
                this.showToast(`Slot ${booking.slotId} reserved.`, 'success');
            }
            await this.refreshData();
        } catch (error) {
            this.showToast(error.message, 'error');
        }
    },

    handleChange(event) {
        if (event.target.id === 'publicFloorFilter') this.floorFilter = event.target.value;
        if (event.target.id === 'publicCategoryFilter') this.categoryFilter = event.target.value;
        if (event.target.id === 'publicFloorFilter' || event.target.id === 'publicCategoryFilter') {
            this.updateSlotList();
        }
    },

    handleInput(event) {
        if (event.target.id !== 'publicSlotSearch') return;
        this.search = event.target.value;
        this.updateSlotList();
    },

    updateSlotList() {
        const grid = document.getElementById('publicSlotGrid');
        if (grid) grid.innerHTML = this.renderSlots();
    },

    showToast(message, type = 'info') {
        const container = document.getElementById('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = `toast ${type}`;
        toast.textContent = message;
        container.appendChild(toast);
        window.setTimeout(() => toast.remove(), 4500);
    },
};

document.addEventListener('DOMContentLoaded', () => void UserPortalPage.init());
