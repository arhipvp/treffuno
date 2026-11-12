export class UpdateFilter {
  private seen=new Set<string>();private revisions=new Map<string,number>();
  accept(key:string,resource:string,revision:number){
    if(this.seen.has(key))return false;
    this.seen.add(key);if(this.seen.size>512)this.seen.delete(this.seen.values().next().value!);
    if(revision<=(this.revisions.get(resource)??-1))return false;
    this.revisions.set(resource,revision);if(this.revisions.size>2048)this.revisions.delete(this.revisions.keys().next().value!);return true;
  }
}
