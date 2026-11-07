const MASTER_ENTITY_COUNTS = {
  branches: 3,
  species: 4,
  breeds: 12,
  employees: 18,
  products: 24,
};

const TRANSACTION_ENTITY_COUNTS = {
  customers: 30,
  pets: 42,
  pet_allergies: 12,
  doctor_schedules: 24,
  appointments: 36,
  visits: 32,
  visit_queues: 32,
  prescriptions: 20,
  prescription_items: 38,
  vaccinations: 16,
  invoices: 30,
  invoice_items: 54,
  payments: 30,
};

function generateMockRows_(entity, loadDate, scale) {
  const count = (MASTER_ENTITY_COUNTS[entity] || TRANSACTION_ENTITY_COUNTS[entity] || 10) * scale;
  const schema = WPH_SCHEMAS[entity];
  const headers = Object.keys(schema.columns);
  const rows = [];
  for (let index = 1; index <= count; index += 1) {
    const row = {};
    headers.forEach(function (column) {
      row[column] = mockValue_(entity, column, schema.columns[column], index, loadDate);
    });
    rows.push(row);
  }
  return rows;
}

function mockValue_(entity, column, rule, index, loadDate) {
  const dayKey = Number(loadDate.replace(/-/g, ''));
  const primaryKey = (WPH_SCHEMAS[entity].primary_key || []).indexOf(column) >= 0;
  if (primaryKey) return dayKey * 1000 + index;

  const fkMap = {
    branch_id: 3,
    species_id: 4,
    breed_id: 12,
    customer_id: 30,
    pet_id: 42,
    doctor_id: 18,
    assigned_doctor_id: 18,
    treating_doctor_id: 18,
    triage_nurse_id: 18,
    administered_by_employee_id: 18,
    doctor_schedule_id: 24,
    appointment_id: 36,
    visit_id: 32,
    prescription_id: 20,
    product_id: 24,
    invoice_id: 30,
  };
  if (fkMap[column]) return dayKey * 1000 + ((index - 1) % fkMap[column]) + 1;

  if (column === 'name') return mockName_(entity, index);
  if (column === 'first_name') return ['กิตติ', 'พรทิพย์', 'นภัส', 'ชลธิชา', 'ธนา'][index % 5];
  if (column === 'last_name') return ['แสงทอง', 'คงเจริญ', 'สุขใจ', 'วัฒนา', 'บุญมี'][index % 5];
  if (column === 'full_name') return 'พนักงาน Wellness Pet ' + index;
  if (column === 'phone') return '08' + String(10000000 + index).slice(-8);
  if (column === 'email') return 'customer' + index + '@example.com';
  if (column === 'employee_code') return 'EMP-' + String(index).padStart(4, '0');
  if (column === 'role') return ['DOCTOR', 'NURSE', 'RECEPTION', 'CASHIER'][index % 4];
  if (column === 'license_no') return index % 4 === 0 ? '' : 'VET-' + String(index).padStart(5, '0');
  if (column === 'certification_no') return '';
  if (column === 'specialty') return index % 3 === 0 ? 'Internal Medicine' : '';
  if (column === 'sku') return 'WPH-' + String(index).padStart(5, '0');
  if (column === 'product_type') return ['MEDICINE', 'VACCINE', 'MEDICAL_SUPPLY', 'SERVICE'][index % 4];
  if (column === 'species_code') return ['DOG', 'CAT', 'RABBIT', 'BIRD'][index % 4];
  if (column === 'breed_code') return 'BR-' + String(index).padStart(3, '0');
  if (column === 'invoice_no') return 'INV-' + loadDate.replace(/-/g, '') + '-' + String(index).padStart(4, '0');
  if (column === 'receipt_no') return 'RCPT-' + loadDate.replace(/-/g, '') + '-' + String(index).padStart(4, '0');
  if (column === 'reference_no') return 'REF-' + String(index).padStart(6, '0');
  if (column === 'payment_method') return ['CASH', 'CARD', 'TRANSFER', 'QR'][index % 4];
  if (column === 'status') return ['ACTIVE', 'COMPLETED', 'PAID'][index % 3];
  if (column === 'visit_type') return index % 2 ? 'WALK_IN' : 'APPOINTMENT';
  if (column === 'sex') return index % 2 ? 'MALE' : 'FEMALE';
  if (column === 'severity') return ['LOW', 'MEDIUM', 'HIGH'][index % 3];
  if (column === 'triage_level') return ['GREEN', 'YELLOW', 'RED'][index % 3];
  if (column === 'country_code') return 'TH';
  if (column === 'province') return 'กรุงเทพมหานคร';
  if (column === 'postal_code') return '10240';
  if (column === 'address_line1') return (10 + index) + '/1 ถนนสุขใจ';
  if (column === 'address_line2') return index % 3 === 0 ? 'อาคาร A' : '';
  if (column === 'subdistrict') return 'หัวหมาก';
  if (column === 'district') return 'บางกะปิ';
  if (column === 'microchip_no') return index % 4 ? 'MC' + String(dayKey) + String(index).padStart(4, '0') : '';
  if (column === 'allergy_name') return ['Chicken', 'Pollen', 'Dust', 'Amoxicillin'][index % 4];
  if (column === 'reaction') return 'Skin irritation';
  if (column === 'batch_no') return 'LOT-' + String(index).padStart(5, '0');
  if (column === 'unit') return ['tablet', 'bottle', 'dose', 'service'][index % 4];
  if (column === 'generic_name') return index % 2 ? 'Generic ' + index : '';
  if (column === 'active_ingredient') return index % 2 ? 'Ingredient ' + index : '';
  if (column === 'strength') return index % 2 ? '50 mg' : '';
  if (column === 'dosage_form') return index % 2 ? 'tablet' : '';
  if (column === 'pack_size') return '10 units';
  if (column === 'description') return 'Wellness Pet item ' + index;
  if (column === 'reason') return 'Annual health check';
  if (column === 'chief_complaint') return 'Routine wellness visit';
  if (column === 'diagnosis_summary') return 'Stable condition';
  if (column === 'treatment_plan') return 'Follow care plan';
  if (column === 'notes' || /_notes$/.test(column)) return index % 3 === 0 ? 'Mock note ' + index : '';
  if (column === 'mixed_breed_detail') return index % 5 === 0 ? 'Mixed breed' : '';
  if (column === 'color') return ['Brown', 'White', 'Black', 'Golden'][index % 4];
  if (column === 'route') return 'oral';
  if (column === 'frequency') return 'twice daily';
  if (column === 'dose_unit') return 'mg';

  if (rule.type === 'timestamp') return mockTimestamp_(loadDate, index);
  if (rule.type === 'date') return mockDate_(loadDate, index);
  if (rule.type === 'boolean') return index % 7 !== 0 ? 'true' : 'false';
  if (rule.type === 'integer') return index;
  if (rule.type === 'decimal') return (index * 1.25 + 1).toFixed(2);
  return rule.required ? entity + '_' + column + '_' + index : '';
}

function mockName_(entity, index) {
  if (entity === 'branches') return ['สุขุมวิท', 'รามอินทรา', 'พระราม 9'][index % 3];
  if (entity === 'species') return ['Dog', 'Cat', 'Rabbit', 'Bird'][index % 4];
  if (entity === 'breeds') return ['Golden Retriever', 'Poodle', 'Shih Tzu', 'Persian', 'British Shorthair'][index % 5];
  if (entity === 'pets') return ['โมจิ', 'ไข่ตุ๋น', 'โกโก้', 'มะลิ', 'ถุงเงิน'][index % 5] + index;
  if (entity === 'products') return 'Wellness Product ' + index;
  return entity + ' ' + index;
}

function mockTimestamp_(loadDate, index) {
  const hour = 8 + (index % 10);
  const minute = (index * 7) % 60;
  return loadDate + 'T' + String(hour).padStart(2, '0') + ':' + String(minute).padStart(2, '0') + ':00+07:00';
}

function mockDate_(loadDate, index) {
  const date = new Date(loadDate + 'T00:00:00+07:00');
  date.setDate(date.getDate() + (index % 30));
  return Utilities.formatDate(date, 'Asia/Bangkok', 'yyyy-MM-dd');
}
