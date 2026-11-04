import assert from "node:assert/strict";
import test from "node:test";
import { parseQuantity, quantity } from "../src/lib/preparation-copy.ts";

test("decimal input stays exact in DE and EN",()=>{
  assert.equal(parseQuantity("0,100","de"),"0.100");
  assert.equal(parseQuantity("0.100","en"),"0.100");
  assert.equal(quantity("123456789.123","de"),"123456789,123");
  assert.equal(quantity("10.000","en"),"10");
  assert.equal(quantity("0.010","de"),"0,01");
  assert.equal(quantity("100","en"),"100");
  for(const value of ["1,000.0","1.000,0","1e3","-1","NaN","0.0001","1,2,3"])assert.throws(()=>parseQuantity(value,"de"));
  assert.throws(()=>parseQuantity("1,5","en"));
});
