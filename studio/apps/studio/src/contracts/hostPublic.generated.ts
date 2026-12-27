import Ajv2020 from 'ajv/dist/2020';
import operation from '../../../../contracts/host_public/operation.schema.json';
import resource_handle from '../../../../contracts/host_public/resource_handle.schema.json';
import telemetry_record from '../../../../contracts/host_public/telemetry_record.schema.json';
import tool_receipt from '../../../../contracts/host_public/tool_receipt.schema.json';

export const HOST_PUBLIC_CONTRACT_VERSION = '0.0.1';
export const digests = {
  operation: '45f5ca386e39f6203133030f6a3a8cf3cdf5fb902c33dba112624ef29438fd2e',
  resource_handle: '4d852f3b143262a8b2f60a5901c09f6bb76b545bd2344e6cb8fa7ce5235d7734',
  telemetry_record: '43f9e5fa5fb8d379cafbfcecf769df68ceca0b0f6ef2bd538e8338000cc2109c',
  tool_receipt: '44555aae1107322e98bc430b913e19a5700e908b41a2f2c82b6e20c5e6fa59c6',
};
const schemas = { operation, resource_handle, tool_receipt, telemetry_record };
const ajv = new Ajv2020({ strictRequired: false, allowUnionTypes: true });
Object.values(schemas).forEach((schema) => ajv.addSchema(schema));
export function validateHost(kind: keyof typeof schemas, value: unknown) {
  return ajv.validate(schemas[kind].$id, value);
}
