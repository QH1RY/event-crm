import { listEvents, recordEvent } from '../../_enquiry_events'
interface Env { DB: D1Database }
// Browser route, behind the Cloudflare Access check in _middleware. Events cannot be edited or deleted.
export const onRequestGet: PagesFunction<Env> = async ({env,params}) => listEvents(env.DB,String(params.id))
export const onRequestPost: PagesFunction<Env> = async ({env,request,params}) =>
  recordEvent(env.DB,String(params.id),await request.json().catch(()=>null),{name:'CRM user',type:'user'})
