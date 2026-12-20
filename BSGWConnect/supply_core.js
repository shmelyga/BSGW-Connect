// Generated from dist/colonization-supply.js; SHA256 34dab7dda58c9160682ced5d8f97c91d5a8b537d2922de472d84e790d9c3a3c4
/* BSGW CIC / Market lookup for local construction projects.
 * Read-only community market offers from the existing /api/v1/trade/search endpoint.
 * Results are planning hints, NOT a reservation, live station inventory, or
 * evidence of a delivery. No market offers are stored in the player's project.
 */
(function (global) {
  "use strict";
  function text(v) { return String(v == null ? "" : v).trim(); }
  function positive(v) { return typeof v === "number" && Number.isFinite(v) && v > 0; }
  function shortageRows(site) {
    return (site && Array.isArray(site.requirements) ? site.requirements : []).map(function (row) {
      var required=Number(row.required),delivered=Number(row.provided),id=text(row.id);
      if(!id||!Number.isSafeInteger(required)||!Number.isSafeInteger(delivered)||required<0||delivered<0)return null;
      return {id:id,name:text(row.name)||id,required:required,delivered:delivered,
        remaining:Math.max(0,required-delivered),searchable:/^[a-z0-9_'-]{2,80}$/.test(id)};
    }).filter(function (r) {return r && r.remaining>0;})
      .sort(function(a,b){return b.remaining-a.remaining||a.name.localeCompare(b.name,"ru");});
  }
  // Aggregate outstanding quantities, never net an overdelivery at one site against another.
  function combinedShortages(sites) {
    var goods=new Map(),seen=new Set(),included=[];
    (sites||[]).forEach(function(site){
      if(!site||!text(site.id)||seen.has(site.id)||site.status==="completed"||site.status==="failed")return;
      seen.add(site.id);
      var rows=shortageRows(site);if(!rows.length)return;
      included.push({id:site.id,name:text(site.name),origin:site.origin==="observed"?"observed":"plan"});
      rows.forEach(function(r){
        var g=goods.get(r.id)||{id:r.id,name:r.name,required:0,provided:0,allocations:[]};
        g.required+=r.remaining;
        g.allocations.push({siteId:site.id,name:text(site.name),origin:site.origin==="observed"?"observed":"plan",remaining:r.remaining});
        goods.set(r.id,g);
      });
    });
    return {requirements:Array.from(goods.values()),sites:included};
  }
  function stationKey(order) {
    // Station names in the same system are unique; identity must remain stable
    // even when one observation lacks the MarketID field.
    return text(order.system).toLocaleLowerCase("en")+"\u001f"+text(order.station).toLocaleLowerCase("en");
  }
  function stationKind(value) {
    var I=global.BSGWColonizationIcons||(typeof require==="function"?require("./colonization-icons.js"):null);
    var kind=I?I.stationKind(value):{label:"\u0422\u0438\u043f \u043d\u0435 \u043e\u043f\u0440\u0435\u0434\u0435\u043b\u0451\u043d",icon:null};return {label:kind.label,icon:kind.icon};
  }
  function offers(payload,maxItems) {
    if(!payload||!Array.isArray(payload.items))return [];
    var seen=new Set();
    return payload.items.filter(function(o){return o&&text(o.system)&&text(o.station)&&positive(o.volume)&&positive(o.price)&&
        typeof o.distance_ly==="number"&&Number.isFinite(o.distance_ly)&&o.distance_ly>=0;})
      .sort(function(a,b){return a.distance_ly-b.distance_ly||a.price-b.price||b.volume-a.volume;})
      .filter(function(o){var key=stationKey(o);if(seen.has(key))return false;seen.add(key);return true;})
      .slice(0,maxItems||20);
  }
  function plan(rows,results,stableMarkers) {
    var counts=new Map();
    var goods=(rows||[]).map(function(row){
      var result=results&&results[row.id],items=result&&result.items?offers(result,50):[];
      items.forEach(function(order){
        var key=stationKey(order),station=counts.get(key)||{key:key,system:order.system,station:order.station,
          station_type:order.station_type,pad:order.pad,distance_ly:order.distance_ly,goods:[],volume:0};
        if(!station.goods.includes(row.name))station.goods.push(row.name);
        station.volume+=Math.min(row.remaining,order.volume);
        station.distance_ly=Math.min(station.distance_ly,order.distance_ly);
        counts.set(key,station);
      });
      return {id:row.id,name:row.name,remaining:row.remaining,searchable:row.searchable,
        status:result&&result.error?"error":result&&result.loading?"loading":result&&Array.isArray(result.items)?
          (items.length?"ready":"empty"):"waiting",error:result&&result.error||"",
        sourceLimit:!!(result&&result.source_limit),items:items};
    });
    var shared=Array.from(counts.values()).filter(function(st){return st.goods.length>=2;})
      .sort(function(a,b){return b.goods.length-a.goods.length||a.distance_ly-b.distance_ly||a.station.localeCompare(b.station,"ru");})
      .slice(0,8);
    // With a session-owned marker list, a station keeps its color and number
    // while other commodity lookups complete asynchronously.
    var markIds=Array.isArray(stableMarkers)?stableMarkers:[];
    shared.forEach(function(st){if(!markIds.includes(st.key))markIds.push(st.key);});
    goods.forEach(function(g){g.items.forEach(function(st){var id=stationKey(st);if(!markIds.includes(id))markIds.push(id);});});
    function mark(order){return markIds.indexOf(stationKey(order))+1;}
    shared.forEach(function(st){st.marker=mark(st);st.kind=stationKind(st.station_type);});
    goods.forEach(function(g){g.items=g.items.map(function(st){return Object.assign({},st,{marker:mark(st),kind:stationKind(st.station_type)});});});
    return {goods:goods,shared:shared,total:goods.length,done:goods.filter(function(g){return g.status==="ready"||g.status==="empty"||g.status==="error";}).length,
      errorCount:goods.filter(function(g){return g.status==="error";}).length};
  }
  function procurement(rows,results,config) {
    // Greedy covering heuristic, not a route solver. Every market offer refers
    // to one station and commodity; never allocate more than its reported stock.
    // Distances are measured from the colony, NOT between supplier stations.
    var mode=config&&config.mode==="nearest"?"nearest":"stops";
    var locks=config&&config.locks&&typeof config.locks==="object"?config.locks:{};
    function lockedKey(id){var value=locks[id];return text(value&&typeof value==="object"?value.key:value);}
    var rawLimit=Number(config&&config.maxStations),maxStations=Number.isSafeInteger(rawLimit)&&rawLimit>0?
      Math.min(config&&config.policy==="v31"?1000:80,rawLimit):80;
    var rowsOfNeed=(rows||[]).filter(function(r){return r&&text(r.id)&&Number.isSafeInteger(r.remaining)&&r.remaining>0;});
    var remaining=new Map(),initial=new Map(),candidates=new Map(),ready=0,failed=0;
    rowsOfNeed.forEach(function(r){
      remaining.set(r.id,r.remaining);initial.set(r.id,r);
      var result=results&&results[r.id];
      if(result&&result.error)failed++;
      if(result&&Array.isArray(result.items)){
        ready++;
        offers(result,config&&config.policy==="v31"?1000:50).forEach(function(order){
          var key=stationKey(order),site=candidates.get(key);
          if(!site){site={key:key,system:order.system,station:order.station,station_type:order.station_type,
            market_id:order.market_id,pad:order.pad,distance_ly:order.distance_ly,xyz:order.xyz,goods:new Map()};candidates.set(key,site);}
          if(!site.goods.has(r.id))site.goods.set(r.id,{volume:Math.floor(order.volume),price:order.price,
            reported_at:order.reported_at});
          site.distance_ly=Math.min(site.distance_ly,order.distance_ly);
        });
      }
    });
    var v31=!!(config&&config.policy==="v31"),picked=[],selected=new Set(),pickedByKey=new Map(),usedByKey=new Map(),estimatedCost=0;
    function available(st,id,offer){return offer.volume-(usedByKey.get(st.key+"|"+id)||0);}
    function useStation(st,usage){
      selected.add(st.key);
      var stationCost=0;
      usage.forEach(function(g){remaining.set(g.id,remaining.get(g.id)-g.tons);stationCost+=g.tons*g.price;});
      estimatedCost+=stationCost;
      usage.forEach(function(g){var key=st.key+"|"+g.id;usedByKey.set(key,(usedByKey.get(key)||0)+g.tons);});
      var existing=pickedByKey.get(st.key);
      if(existing){usage.forEach(function(g){var old=existing.goods.find(function(x){return x.id===g.id;});if(old)old.tons+=g.tons;else existing.goods.push(g);});existing.cost+=stationCost;}
      else{var item={key:st.key,system:st.system,station:st.station,station_type:st.station_type,
        pad:st.pad,distance_ly:st.distance_ly,xyz:st.xyz,goods:usage,cost:stationCost};picked.push(item);pickedByKey.set(st.key,item);}
    }
    // Pinned suppliers get their allocation first, even when another supplier
    // would score better. Other stations cannot take the pinned commodity.
    rowsOfNeed.forEach(function(row){
      if(!lockedKey(row.id)||picked.length>=maxStations)return;
      var st=candidates.get(lockedKey(row.id));
      if(!st||selected.has(st.key))return;
      var usage=[];
      st.goods.forEach(function(offer,id){
        if(lockedKey(id)&&lockedKey(id)!==st.key||v31&&lockedKey(id)!==st.key)return;
        var amount=Math.min(remaining.get(id)||0,offer.volume);
        if(amount>0)usage.push({id:id,name:initial.get(id).name,tons:amount,stock:offer.volume,
          price:offer.price,reported_at:offer.reported_at});
      });
      if(usage.length)useStation(st,usage);
    });
    function tier(st){
      if(!config||config.policy!=="v31")return 0;
      var type=text(st.station_type).toLowerCase();
      var here=String(config.currentMarketId||"");
      if(/^[1-9][0-9]*$/.test(here)&&here===String(st.market_id))return 0;
      if(/carrier/.test(type))return 5;
      var local=text(config.reference).toLowerCase()===text(st.system).toLowerCase();
      var ground=/crater|planetary|surface|settlement/.test(type)||
        !/orbis|coriolis|ocellus|outpost|mega.?ship|asteroid|starport|orbital/.test(type);
      return (local?1:3)+(ground?1:0);
    }
    while(v31||picked.length<maxStations){
      // A pinned lower-tier port must not absorb unrelated goods. Determine
      // each good's available tier before the station cap: the cap is not a
      // reason to bypass orbital stock, even if a ground port is already used.
      var bestTierByGood=new Map();
      if(v31)candidates.forEach(function(st){st.goods.forEach(function(offer,id){
        if(lockedKey(id)||!(remaining.get(id)>0)||available(st,id,offer)<=0)return;
        bestTierByGood.set(id,Math.min(bestTierByGood.has(id)?bestTierByGood.get(id):Infinity,tier(st)));
      });});
      var best=null,bestScore=-1,bestUsage=null,bestTier=Infinity;
      candidates.forEach(function(st){
        if(selected.has(st.key)&&!v31||!selected.has(st.key)&&picked.length>=maxStations)return;
        var usage=[],fractions=0;
        st.goods.forEach(function(offer,id){
          if(lockedKey(id)&&lockedKey(id)!==st.key)return;
          if(v31&&!lockedKey(id)&&tier(st)!==bestTierByGood.get(id))return;
          var need=remaining.get(id)||0,amount=Math.min(need,v31?available(st,id,offer):offer.volume);
          if(amount>0){usage.push({id:id,name:initial.get(id).name,tons:amount,stock:offer.volume,
            price:offer.price,reported_at:offer.reported_at});fractions+=amount/initial.get(id).remaining;}
        });
        if(!usage.length)return;
        // "\u041c\u0435\u043d\u044c\u0448\u0435 \u0441\u0442\u0430\u043d\u0446\u0438\u0439" rewards multi-commodity coverage; "\u0411\u043b\u0438\u0436\u0435"
        // strongly favors proximity to the construction system.
        var distancePenalty=mode==="nearest"?15:200;
        var score=(mode==="nearest"?usage.length+fractions:usage.length*2+fractions*4)/
          (1+st.distance_ly/distancePenalty);
        var stationTier=tier(st);
        if(stationTier<bestTier||stationTier===bestTier&&(score>bestScore+1e-9||Math.abs(score-bestScore)<1e-9&&best&&
            (st.distance_ly<best.distance_ly||st.distance_ly===best.distance_ly&&st.key<best.key))){
          best=st;bestScore=score;bestUsage=usage;bestTier=stationTier;
        }
      });
      if(!best)break;
      useStation(best,bestUsage);
    }
    var missing=rowsOfNeed.map(function(r){return {id:r.id,name:r.name,tons:remaining.get(r.id)};})
      .filter(function(r){return r.tons>0;});
    var requiredTons=rowsOfNeed.reduce(function(sum,r){return sum+r.remaining;},0),
      missingTons=missing.reduce(function(sum,r){return sum+r.tons;},0);
    return {stations:picked,missing:missing,requiredTons:requiredTons,coveredTons:requiredTons-missingTons,
      estimatedCost:estimatedCost,ready:ready,failed:failed,total:rowsOfNeed.length,
      isPartial:ready+failed<rowsOfNeed.length,mode:mode,maxStations:maxStations};
  }
  function cargoTrips(procurementPlan,rawCapacity,config) {
    // A trip is a loaded delivery from ONE supplier to the construction site.
    // Each supplier is visited independently; this is not an optimized itinerary.
    // Load previews are bounded, even when a site requires millions of tons.
    if(rawCapacity===null||rawCapacity===undefined||text(rawCapacity)==="")return null;
    var capacity=Number(rawCapacity);
    if(!Number.isSafeInteger(capacity)||capacity<1||capacity>100000)return null;
    var requested=config&&config.previewLimit;
    var previewLimit=Number.isSafeInteger(requested)?Math.max(0,Math.min(30,requested)):8;
    var coveredTons=0,deliveryTrips=0;
    var stations=(procurementPlan&&Array.isArray(procurementPlan.stations)?procurementPlan.stations:[]).map(function(st){
      var goods=(Array.isArray(st.goods)?st.goods:[]).filter(function(g){return g&&Number.isSafeInteger(g.tons)&&g.tons>0;});
      var tons=goods.reduce(function(sum,g){return sum+g.tons;},0),trips=Math.ceil(tons/capacity);
      coveredTons+=tons;deliveryTrips+=trips;
      var loads=[],current=null;
      goods.forEach(function(g){
        var remaining=g.tons;
        while(remaining>0&&(loads.length<previewLimit||current&&current.tons<capacity)){
          if(!current||current.tons===capacity){current={number:loads.length+1,tons:0,goods:[]};loads.push(current);}
          var portion=Math.min(remaining,capacity-current.tons);
          current.goods.push({id:g.id,name:g.name,tons:portion});
          current.tons+=portion;remaining-=portion;
        }
      });
      return {key:st.key,system:st.system,station:st.station,tons:tons,trips:trips,
        loads:loads,hiddenTrips:Math.max(0,trips-loads.length)};
    });
    return {capacity:capacity,coveredTons:coveredTons,minimumTrips:Math.ceil(coveredTons/capacity),
      deliveryTrips:deliveryTrips,stations:stations};
  }
  function carrierStock(rows,inventory) {
    // Manual carrier inventory is NOT a construction delivery. Blank and zero
    // have different meanings: unknown stock versus explicitly entered 0 t.
    var known=inventory&&typeof inventory==="object"&&!Array.isArray(inventory)?inventory:{};
    var goods=[],neededTons=0,aboardTons=0,readyTons=0,unknownCount=0;
    (rows||[]).forEach(function(row){
      if(!row||!text(row.id)||!Number.isSafeInteger(row.remaining)||row.remaining<1)return;
      var value=Object.prototype.hasOwnProperty.call(known,row.id)?known[row.id]:null;
      var valid=Number.isSafeInteger(value)&&value>=0&&value<=1000000000;
      var available=valid?value:null,ready=valid?Math.min(row.remaining,available):0;
      if(!valid)unknownCount++;
      neededTons+=row.remaining;aboardTons+=valid?value:0;readyTons+=ready;
      goods.push({id:row.id,name:row.name,remaining:row.remaining,aboard:available,
        ready:ready,toBuy:Math.max(0,row.remaining-ready),searchable:row.searchable});
    });
    return {goods:goods,neededTons:neededTons,aboardTons:aboardTons,readyTons:readyTons,
      shortTons:neededTons-readyTons,unknownCount:unknownCount,recordedCount:goods.length-unknownCount,
      purchaseRows:goods.filter(function(g){return g.toBuy>0;}).map(function(g){return {
        id:g.id,name:g.name,remaining:g.toBuy,searchable:g.searchable};}),
      unloadGoods:goods.filter(function(g){return g.ready>0;}).map(function(g){return {
        id:g.id,name:g.name,tons:g.ready};})};
  }
  // A fresh own snapshot replaces manual cargo, never adds to it.
  function procurementPreferences(raw){
    raw=raw&&typeof raw==="object"&&!Array.isArray(raw)?raw:{};
    function pick(name,values,fallback){return values.includes(raw[name])?raw[name]:fallback;}
    return {radius:Number.isInteger(raw.radius)&&raw.radius>=10&&raw.radius<=500?raw.radius:30,
      age:pick("age",[3,7,14,30],7),carriers:pick("carriers",["exclude","all","only"],"exclude"),
      pad:pick("pad",["auto","any","M","L"],"auto"),planMode:pick("planMode",["stops","nearest"],"stops"),
      maxStops:pick("maxStops",[0,3,5,8,12,20],0),viewMode:pick("viewMode",["goods","stations"],"stations"),
      stationSort:pick("stationSort",["goods","distance"],"distance"),
      ageHours:[1,6,24,72,168,336,720].includes(raw.ageHours)?raw.ageHours:null,alternatives:raw.alternatives===true,countOthers:raw.countOthers!==false,manualCapacity:raw.manualCapacity===true,
      cargoCapacity:Number.isSafeInteger(raw.cargoCapacity)&&raw.cargoCapacity>0&&raw.cargoCapacity<=100000?raw.cargoCapacity:null};
  }
  function cooperativeStock(rows,manual,pilots,countOthers) {
    var fresh=Array.isArray(pilots)?pilots:[],own=fresh.find(function(p){return p.own;});
    var inventory=Object.create(null);
    if(own)(rows||[]).forEach(function(r){inventory[r.id]=Object.hasOwn(own.goods,r.id)?own.goods[r.id]:0;});
    else Object.assign(inventory,manual||{});
    var stock=carrierStock(rows,inventory),otherTons=0;
    stock.goods.forEach(function(g){
      var other=fresh.filter(function(p){return !p.own;}).reduce(function(n,p){
        var v=Object.hasOwn(p.goods,g.id)?p.goods[g.id]:0;
        return n+(Number.isSafeInteger(v)&&v>0?v:0);
      },0);
      g.other=other;g.otherReady=countOthers===false?0:Math.min(g.toBuy,other);otherTons+=g.otherReady;
      g.toBuy-=g.otherReady;
    });
    stock.otherTons=otherTons;stock.shortTons-=otherTons;stock.ownLive=!!own;
    stock.purchaseRows=stock.goods.filter(function(g){return g.toBuy>0;}).map(function(g){
      return {id:g.id,name:g.name,remaining:g.toBuy,searchable:g.searchable};
    });
    return stock;
  }
  var api=Object.freeze({shortageRows:shortageRows,combinedShortages:combinedShortages,stationKind:stationKind,stationKey:stationKey,
    offers:offers,plan:plan,procurement:procurement,cargoTrips:cargoTrips,carrierStock:carrierStock,cooperativeStock:cooperativeStock,procurementPreferences:procurementPreferences});
  global.BSGWColonizationSupply=api;
  if(typeof module!=="undefined"&&module.exports)module.exports=api;
})(typeof window==="undefined"?globalThis:window);
