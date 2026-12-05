// Generated from dist/colonization-presentation.js; SHA256 e6eb03132913aa167c594007446d380c44fba1418ea8c758866fd3569988a902
/* Canonical A presentation helpers, shared by portal and native HUD. No allocation algorithm here. */
(function (global) {
  "use strict";
  var S =
    global.BSGWColonizationSupply ||
    (typeof require === "function"
      ? require("./colonization-supply.js")
      : null);
  function fmt(x) {
    return Number.isFinite(x) ? x.toLocaleString("ru-RU") : "\u2014";
  }

  function boundedOffers(payload) {
    return S.offers(payload, 1000).sort(function (a, b) {
      return (
        a.distance_ly - b.distance_ly ||
        S.stationKey(a).localeCompare(S.stationKey(b))
      );
    });
  }

  function complete(payload) {
    return !!(
      payload &&
      Array.isArray(payload.items) &&
      payload.source_limit === false &&
      Number.isSafeInteger(payload.matched) &&
      payload.matched <= payload.items.length &&
      payload.items.length <= 1000 &&
      !payload.error &&
      !payload.loading
    );
  }

  function stationRows(session, need, plan) {
    var map = new Map(),
      assign = new Map(
        plan.stations.map(function (st) {
          return [st.key, st];
        })
      );
    need.forEach(function (g) {
      if (!(g.remaining > 0)) return;
      var result = session.results[g.id],
        offers = boundedOffers(result),
        unique = offers.length === 1 && complete(result);
      offers.forEach(function (o) {
        var key = S.stationKey(o),
          st = map.get(key),
          allocated = assign.get(key),
          take =
            allocated &&
            allocated.goods.find(function (x) {
              return x.id === g.id;
            }),
          tons = take ? take.tons : 0;
        if (!allocated || (!tons && !session.alternatives)) return;
        if (!st) {
          st = {
            key: key,
            order: o,
            goods: [],
            tons: allocated
              ? allocated.goods.reduce(function (n, x) {
                  return n + x.tons;
                }, 0)
              : 0
          };
          map.set(key, st);
        }
        st.goods.push({
          id: g.id,
          name: g.name,
          tons: tons,
          alternative: Math.min(g.remaining, Math.floor(o.volume)),
          color: tons ? (unique ? "unique" : "recommended") : "alternative",
          locked: session.locks[g.id] && session.locks[g.id].key === key,
          explanation: allocationExplanation(g, o, tons, plan)
        });
      });
    });
    return Array.from(map.values()).sort(function (a, b) {
      return (
        a.order.distance_ly - b.order.distance_ly || a.key.localeCompare(b.key)
      );
    });
  }

  function allocationExplanation(g, order, tons, plan) {
    var sources = plan.stations
        .map(function (st) {
          var good = st.goods.find(function (x) {
            return x.id === g.id;
          });
          return good && good.tons > 0
            ? { key: st.key, station: st.station, tons: good.tons }
            : null;
        })
        .filter(Boolean),
      assigned = sources.reduce(function (n, x) {
        return n + x.tons;
      }, 0),
      missing = Math.max(0, g.remaining - assigned),
      others = sources.filter(function (x) {
        return x.key !== S.stationKey(order);
      });
    function list(items) {
      var labels = items.slice(0, 3).map(function (x) {
        return x.station + " \u2014 " + fmt(x.tons) + " \u0442";
      });
      if (items.length > 3)
        labels.push(
          "\u0435\u0449\u0451 " +
            fmt(items.length - 3) +
            " \u0441\u0442\u0430\u043d\u0446\u0438\u0439 \u2014 " +
            fmt(
              items.slice(3).reduce(function (n, x) {
                return n + x.tons;
              }, 0)
            ) +
            " \u0442"
        );
      return labels.join(", ");
    }
    if (!tons)
      return assigned
        ? "\u0417\u0430\u043a\u0443\u043f\u043a\u0430 \u00ab" +
            g.name +
            "\u00bb \u0440\u0430\u0441\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u0430: " +
            list(sources) +
            ". \u041f\u0440\u0435\u0434\u043b\u043e\u0436\u0435\u043d\u0438\u0435 " +
            order.station +
            " \u043d\u0435 \u0432\u043a\u043b\u044e\u0447\u0435\u043d\u043e \u0432 \u043f\u043b\u0430\u043d."
        : "";
    if (sources.length < 2 && !missing) return "";
    var description =
      order.station +
      " \u043f\u043e\u043a\u0440\u044b\u0432\u0430\u0435\u0442 " +
      fmt(tons) +
      " \u0438\u0437 " +
      fmt(g.remaining) +
      " \u0442 \u00ab" +
      g.name +
      "\u00bb.";
    if (others.length)
      description +=
        " \u041e\u0441\u0442\u0430\u043b\u044c\u043d\u044b\u0435 " +
        fmt(assigned - tons) +
        " \u0442 \u0440\u0430\u0441\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u044b: " +
        list(others) +
        (order.volume < g.remaining ? " \u0438\u0437-\u0437\u0430 \u043d\u0435\u0434\u043e\u0441\u0442\u0430\u0442\u043e\u0447\u043d\u043e\u0433\u043e \u0437\u0430\u043f\u0430\u0441\u0430" : "") +
        ".";
    if (missing)
      description +=
        " \u0415\u0449\u0451 " +
        fmt(missing) +
        " \u0442 \u043d\u0435 \u0440\u0430\u0441\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u044b \u043f\u043e \u043d\u0430\u0439\u0434\u0435\u043d\u043d\u044b\u043c \u043f\u0440\u0435\u0434\u043b\u043e\u0436\u0435\u043d\u0438\u044f\u043c.";
    return description;
  }

  var api = {
    boundedOffers: boundedOffers,
    complete: complete,
    stationRows: stationRows,
    allocationExplanation: allocationExplanation
  };
  global.BSGWColonizationPresentation = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window === "undefined" ? globalThis : window);
