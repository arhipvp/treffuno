type Draft={body:string;reply:string|null;key:string};
const entries=new Map<string,Draft>();
export function draftFor(path:string){return entries.get(path)??{body:"",reply:null,key:crypto.randomUUID()};}
export function saveDraft(path:string,value:Draft){entries.set(path,value);if(entries.size>100)entries.delete(entries.keys().next().value!);}
export function clearDraft(path:string){entries.delete(path);}
export function clearDiscussionDrafts(eventId?:string){for(const key of entries.keys())if(!eventId||key.includes(eventId))entries.delete(key);}
