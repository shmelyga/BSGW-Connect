/* Native data-only host. Trusted packaged planner; JSON is parsed, never eval'd. */
var globalThis = this;
var coreModule = {exports:{}};
var presentationModule = {exports:{}};
(function () {
  var hop = Object.prototype.hasOwnProperty;
  if (!Object.keys) Object.keys=function(o){var a=[],k;for(k in o)if(hop.call(o,k))a.push(k);return a;};
  if (!Object.create) Object.create=function(){return {};};
  if (!Object.freeze) Object.freeze=function(o){return o;};
  Object.hasOwn=function(o,k){return hop.call(o,k);};
  Object.assign=function(o){for(var i=1;i<arguments.length;i++){var s=arguments[i];if(s)for(var k in s)if(hop.call(s,k))o[k]=s[k];}return o;};
  if (!Array.isArray) Array.isArray=function(a){return Object.prototype.toString.call(a)==='[object Array]';};
  Array.from=function(a){return Array.prototype.slice.call(a);};
  if (!Array.prototype.indexOf) Array.prototype.indexOf=function(v){for(var i=0;i<this.length;i++)if(this[i]===v)return i;return -1;};
  if (!Array.prototype.forEach) Array.prototype.forEach=function(f,t){for(var i=0;i<this.length;i++)if(i in this)f.call(t,this[i],i,this);};
  if (!Array.prototype.map) Array.prototype.map=function(f,t){var a=[];this.forEach(function(v,i,s){a.push(f.call(t,v,i,s));});return a;};
  if (!Array.prototype.filter) Array.prototype.filter=function(f,t){var a=[];this.forEach(function(v,i,s){if(f.call(t,v,i,s))a.push(v);});return a;};
  if (!Array.prototype.some) Array.prototype.some=function(f){for(var i=0;i<this.length;i++)if(f(this[i],i,this))return true;return false;};
  if (!Array.prototype.every) Array.prototype.every=function(f){for(var i=0;i<this.length;i++)if(!f(this[i],i,this))return false;return true;};
  if (!Array.prototype.reduce) Array.prototype.reduce=function(f,v){for(var i=0;i<this.length;i++)v=f(v,this[i],i,this);return v;};
  if (!String.prototype.trim) String.prototype.trim=function(){return this.replace(/^\s+|\s+$/g,'');};
  Array.prototype.find=function(f){for(var i=0;i<this.length;i++)if(f(this[i],i,this))return this[i];};
  Array.prototype.includes=function(v){return this.indexOf(v)>=0;};
  Number.isFinite=function(v){return typeof v==='number'&&isFinite(v);};
  Number.isInteger=function(v){return Number.isFinite(v)&&Math.floor(v)===v;};
  Number.isSafeInteger=function(v){return Number.isInteger(v)&&Math.abs(v)<=9007199254740991;};
  // Deliberately use the same ES3-compatible implementations in Node QA too.
  globalThis.Map=function(entries){this.items=[];this.size=0;var self=this;if(entries)entries.forEach(function(p){self.set(p[0],p[1]);});};
  globalThis.Map.prototype.has=function(k){return this.items.some(function(p){return p[0]===k;});};
  globalThis.Map.prototype.get=function(k){var p=this.items.find(function(p){return p[0]===k;});return p?p[1]:undefined;};
  globalThis.Map.prototype.set=function(k,v){var p=this.items.find(function(p){return p[0]===k;});if(p)p[1]=v;else this.items.push([k,v]);this.size=this.items.length;return this;};
  globalThis.Map.prototype.forEach=function(f,t){var self=this;this.items.slice().forEach(function(p){f.call(t,p[1],p[0],self);});};
  globalThis.Map.prototype.values=function(){return this.items.map(function(p){return p[1];});};
  globalThis.Map.prototype.keys=function(){return this.items.map(function(p){return p[0];});};
  globalThis.Set=function(values){this.items=[];this.size=0;var self=this;if(values)values.forEach(function(v){self.add(v);});};
  globalThis.Set.prototype.has=function(v){return this.items.indexOf(v)>=0;};
  globalThis.Set.prototype.add=function(v){if(!this.has(v))this.items.push(v);this.size=this.items.length;return this;};
  globalThis.Set.prototype.forEach=function(f){this.items.forEach(f);};
})();
var Map=globalThis.Map, Set=globalThis.Set;
function parseJSON(text) {
  var i=0,depth=0;
  function ws(){while(/\s/.test(text.charAt(i))&&i<text.length)i++;}
  function string(){var out='';i++;while(i<text.length){var c=text.charAt(i++);if(c==='"')return out;if(c==='\\'){c=text.charAt(i++);var escapes={'"':'"','\\':'\\','/':'/','b':'\b','f':'\f','n':'\n','r':'\r','t':'\t'};if(c==='u'){var h=text.substr(i,4);if(!/^[a-fA-F0-9]{4}$/.test(h))throw Error('json_unicode');out+=String.fromCharCode(parseInt(h,16));i+=4;}else if(Object.hasOwn(escapes,c))out+=escapes[c];else throw Error('json_escape');}else {if(c.charCodeAt(0)<32)throw Error('json_string');out+=c;}}throw Error('json_string');}
  function value(){ws();if(++depth>40)throw Error('json_depth');var c=text.charAt(i),v,k;if(c==='"')v=string();else if(c==='{'||c==='['){var array=c==='[';v=array?[]:{};i++;ws();if(text.charAt(i)!==(array?']':'}'))while(true){ws();if(array)v.push(value());else {if(text.charAt(i)!=='"')throw Error('json_key');k=string();if(k==='__proto__'||k==='constructor'||k==='prototype'||Object.hasOwn(v,k))throw Error('json_key');ws();if(text.charAt(i++)!==':')throw Error('json_colon');v[k]=value();}ws();if(text.charAt(i)!==',')break;i++;}if(text.charAt(i++)!==(array?']':'}'))throw Error('json_close');}else {var token=/^(true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)/.exec(text.substr(i));if(!token)throw Error('json_value');i+=token[0].length;v=token[0]==='true'?true:token[0]==='false'?false:token[0]==='null'?null:Number(token[0]);if(typeof v==='number'&&!isFinite(v))throw Error('json_number');}depth--;return v;}
  var result=value();ws();if(i!==text.length)throw Error('json_end');return result;
}
function stringifyJSON(v){
  function quote(s){return '"'+s.replace(/["\\\x00-\x1f\x7f-\uffff]/g,function(c){var h=c.charCodeAt(0).toString(16);return '\\u'+('0000'+h).slice(-4);})+'"';}
  if(v===null||typeof v==='undefined')return 'null';if(typeof v==='string')return quote(v);if(typeof v==='boolean')return String(v);if(typeof v==='number')return isFinite(v)?String(v):'null';if(Array.isArray(v))return '['+v.map(stringifyJSON).join(',')+']';return '{'+Object.keys(v).filter(function(k){return typeof v[k]!=='undefined';}).map(function(k){return quote(k)+':'+stringifyJSON(v[k]);}).join(',')+'}';
}
function calculate(input){
  var S=coreModule.exports;
  if(input.allocatedPlan)return {plan:input.allocatedPlan,trips:S.cargoTrips(input.allocatedPlan,input.capacity),stock:null};
  var rows=input.need||[],stock=input.stock?S.cooperativeStock(input.rows||[],input.own||{},input.pilots||[],true):null;
  if(stock)rows=stock.purchaseRows;
  var plan=S.procurement(rows,input.results||{},{policy:'v31',reference:input.reference,currentMarketId:input.currentMarketId,mode:input.mode||'stops',locks:input.locks||{},maxStations:1000});
  var presentation=presentationModule.exports.stationRows({results:input.results||{},locks:input.locks||{},alternatives:true},rows,plan);
  return {plan:plan,trips:S.cargoTrips(plan,input.capacity),stock:stock,presentation:presentation};
}
(function(){
  var source,input,out;
  if(typeof WScript!=='undefined'){
    var fso=new ActiveXObject('Scripting.FileSystemObject'),folder=fso.GetParentFolderName(WScript.ScriptFullName);
    var names=['icons_core.js','supply_core.js','presentation_core.js'];
    for(var i=0;i<names.length;i++){var f=fso.OpenTextFile(folder+'\\'+names[i],1);source=f.ReadAll();f.Close();var module=i===1?coreModule:i===2?presentationModule:{exports:{}};eval(source);}
    f=fso.OpenTextFile(WScript.Arguments(0),1,false,-1);input=f.ReadAll();f.Close();
    out=calculate(parseJSON(input));f=fso.CreateTextFile(WScript.Arguments(1),true,true);f.Write(stringifyJSON(out));f.Close();
  } else {
    var fs=require('fs'),path=require('path'),names=['icons_core.js','supply_core.js','presentation_core.js'];
    for(var i=0;i<names.length;i++){source=fs.readFileSync(path.join(__dirname,names[i]),'ascii');var module=i===1?coreModule:i===2?presentationModule:{exports:{}};eval(source);}
    input=fs.readFileSync(process.argv[2],'utf16le').replace(/^\ufeff/,'');out=calculate(parseJSON(input));fs.writeFileSync(process.argv[3],'\ufeff'+stringifyJSON(out),'utf16le');
  }
})();
