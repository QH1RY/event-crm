import { requireAIClient } from '../../_auth'
import { listEvents, recordEvent } from '../../../_enquiry_events'
interface Env { DB: D1Database }
// Assistant route. Payment and booking confirmation are refused for AI clients inside recordEvent.
export const onRequestGet: PagesFunction<Env> = async ({env,request,params}) => {
  const auth=await requireAIClient(env,request,'read'); if(auth.error)return auth.error
  return listEvents(env.DB,String(params.id))
}
export const onRequestPost: PagesFunction<Env> = async ({env,request,params}) => {
  const auth=await requireAIClient(env,request,'update'); if(auth.error)return auth.error
  return recordEvent(env.DB,String(params.id),await request.json().catch(()=>null),{name:auth.client!.name,type:'ai'})
}
