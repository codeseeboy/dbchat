// The same shop as demo/init.sql, in documents: items are inside orders, the address is nested.
db = db.getSiblingDB("shop");
const range = (n) => Array.from({ length: n }, (_, k) => k + 1);
const price = (id) => 5 + id * 3.25;
db.customers.insertMany(range(60).map((i) => ({
  _id: i, name: `Customer ${i}`, email: `customer${i}@example.com`, password_hash: `hash${i}`,
  address: { country: ["India", "Germany", "Brazil", "Japan"][i % 4], phone: `+00 555 ${1000 + i}` },
  created_at: new Date(Date.UTC(2024, 0, 1 + i * 7)),
})));
db.products.insertMany(range(24).map((i) => ({
  _id: i, name: `${["Lamp", "Desk", "Chair", "Mug", "Notebook", "Pen"][i % 6]} ${i}`,
  category: ["Lighting", "Furniture", "Furniture", "Kitchen", "Office", "Office"][i % 6],
  price: price(i), stock: (i * 13) % 12,
})));
db.orders.insertMany(range(300).map((i) => ({
  _id: i, customer_id: 1 + ((i * 17) % 50),
  status: ["delivered", "delivered", "shipped", "pending", "cancelled"][i % 5],
  ordered_at: new Date(Date.UTC(2025, 0, 1, 9 + i * 29)),
  items: [0, 1, 2].map((n) => {
    const product_id = 1 + ((i * 5 + n * 7) % 24);
    return { product_id, quantity: 1 + ((i + n) % 4), unit_price: price(product_id) };
  }),
})));
db.employees.insertMany(range(12).map((i) => ({ _id: i, name: `Employee ${i}`, salary: 30000 + i * 1500 })));
db.createUser({ user: "chatbot_reader", pwd: "demo_reader", roles: [{ role: "read", db: "shop" }] });
db.createUser({ user: "chatbot_writer", pwd: "demo_writer", roles: [{ role: "readWrite", db: "shop" }] });
