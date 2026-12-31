-- QueryGuard: Production-style E-Commerce Operations Schema (MySQL 8.0)
-- Designed to represent realistic joins, enums, soft deletes, and strict ONLY_FULL_GROUP_BY analytics.

CREATE DATABASE IF NOT EXISTS commerce_ops
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE commerce_ops;

CREATE TABLE IF NOT EXISTS customers (
    customer_id INT AUTO_INCREMENT PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(160) NOT NULL UNIQUE,
    region ENUM('North', 'South', 'East', 'West') NOT NULL,
    tier ENUM('standard', 'pro', 'enterprise') NOT NULL DEFAULT 'standard',
    created_at DATE NOT NULL,
    is_deleted TINYINT(1) NOT NULL DEFAULT 0,
    INDEX idx_customers_region_tier (region, tier)
) ENGINE=InnoDB COMMENT='Registered customer accounts with region and subscription tier';

CREATE TABLE IF NOT EXISTS products (
    product_id INT AUTO_INCREMENT PRIMARY KEY,
    sku VARCHAR(32) NOT NULL UNIQUE,
    product_name VARCHAR(160) NOT NULL,
    category ENUM('electronics', 'home', 'apparel', 'office', 'fitness') NOT NULL,
    unit_price DECIMAL(10,2) NOT NULL,
    supplier_name VARCHAR(120) NOT NULL,
    active TINYINT(1) NOT NULL DEFAULT 1,
    INDEX idx_products_category (category)
) ENGINE=InnoDB COMMENT='Product catalog with SKU, pricing, and supplier metadata';

CREATE TABLE IF NOT EXISTS marketing_campaigns (
    campaign_id INT AUTO_INCREMENT PRIMARY KEY,
    campaign_name VARCHAR(120) NOT NULL,
    channel ENUM('email', 'paid_search', 'social', 'affiliate') NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    budget_usd DECIMAL(12,2) NOT NULL,
    conversions INT NOT NULL DEFAULT 0
) ENGINE=InnoDB COMMENT='Marketing campaign spend and top-level attribution metrics';

CREATE TABLE IF NOT EXISTS orders (
    order_id INT AUTO_INCREMENT PRIMARY KEY,
    customer_id INT NOT NULL,
    campaign_id INT NULL,
    order_date DATE NOT NULL,
    status ENUM('completed', 'cancelled', 'refunded', 'pending') NOT NULL,
    total_amount DECIMAL(10,2) NOT NULL,
    currency VARCHAR(3) NOT NULL DEFAULT 'USD',
    is_deleted TINYINT(1) NOT NULL DEFAULT 0,
    CONSTRAINT fk_orders_customer FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
    CONSTRAINT fk_orders_campaign FOREIGN KEY (campaign_id) REFERENCES marketing_campaigns(campaign_id),
    INDEX idx_orders_date_status (order_date, status),
    INDEX idx_orders_customer (customer_id)
) ENGINE=InnoDB COMMENT='Customer purchase orders; exclude is_deleted = 1 for reporting';

CREATE TABLE IF NOT EXISTS order_items (
    order_item_id INT AUTO_INCREMENT PRIMARY KEY,
    order_id INT NOT NULL,
    product_id INT NOT NULL,
    quantity INT NOT NULL,
    unit_price DECIMAL(10,2) NOT NULL,
    CONSTRAINT fk_order_items_order FOREIGN KEY (order_id) REFERENCES orders(order_id),
    CONSTRAINT fk_order_items_product FOREIGN KEY (product_id) REFERENCES products(product_id),
    INDEX idx_order_items_order (order_id),
    INDEX idx_order_items_product (product_id)
) ENGINE=InnoDB COMMENT='Line items belonging to customer orders';

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id INT AUTO_INCREMENT PRIMARY KEY,
    order_id INT NOT NULL,
    carrier ENUM('FastFreight', 'SwiftShip', 'NorthStar', 'EcoPost') NOT NULL,
    shipped_date DATE NOT NULL,
    promised_date DATE NOT NULL,
    delivered_date DATE NULL,
    delivery_days INT NULL,
    status ENUM('delivered', 'delayed', 'lost', 'in_transit') NOT NULL,
    CONSTRAINT fk_shipments_order FOREIGN KEY (order_id) REFERENCES orders(order_id),
    INDEX idx_shipments_carrier_date (carrier, shipped_date),
    INDEX idx_shipments_order (order_id)
) ENGINE=InnoDB COMMENT='Outbound fulfillment records and carrier delivery SLAs';

CREATE TABLE IF NOT EXISTS payments (
    payment_id INT AUTO_INCREMENT PRIMARY KEY,
    order_id INT NOT NULL,
    gateway ENUM('Stripe', 'PayFast', 'Adyen') NOT NULL,
    method ENUM('card', 'wallet', 'bank_transfer') NOT NULL,
    amount DECIMAL(10,2) NOT NULL,
    status ENUM('succeeded', 'failed', 'pending') NOT NULL,
    error_code VARCHAR(40) NULL,
    payment_date DATE NOT NULL,
    CONSTRAINT fk_payments_order FOREIGN KEY (order_id) REFERENCES orders(order_id),
    INDEX idx_payments_gateway_date (gateway, payment_date),
    INDEX idx_payments_order (order_id)
) ENGINE=InnoDB COMMENT='Payment gateway transactions and failure error codes';

CREATE TABLE IF NOT EXISTS refunds (
    refund_id INT AUTO_INCREMENT PRIMARY KEY,
    order_id INT NOT NULL,
    refund_date DATE NOT NULL,
    amount DECIMAL(10,2) NOT NULL,
    reason ENUM('late_delivery', 'damaged', 'wrong_item', 'buyer_remorse', 'duplicate_charge') NOT NULL,
    refund_status ENUM('processed', 'pending', 'rejected') NOT NULL DEFAULT 'processed',
    CONSTRAINT fk_refunds_order FOREIGN KEY (order_id) REFERENCES orders(order_id),
    INDEX idx_refunds_date_reason (refund_date, reason),
    INDEX idx_refunds_order (order_id)
) ENGINE=InnoDB COMMENT='Refund ledger linked to orders with standardized reason codes';

CREATE TABLE IF NOT EXISTS support_tickets (
    ticket_id INT AUTO_INCREMENT PRIMARY KEY,
    customer_id INT NOT NULL,
    order_id INT NULL,
    created_date DATE NOT NULL,
    category ENUM('shipping_delay', 'refund_request', 'payment_issue', 'product_question', 'account') NOT NULL,
    priority ENUM('low', 'medium', 'high', 'urgent') NOT NULL,
    status ENUM('open', 'resolved', 'escalated') NOT NULL,
    resolution_hours DECIMAL(6,2) NULL,
    CONSTRAINT fk_tickets_customer FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
    CONSTRAINT fk_tickets_order FOREIGN KEY (order_id) REFERENCES orders(order_id),
    INDEX idx_tickets_date_category (created_date, category),
    INDEX idx_tickets_order (order_id)
) ENGINE=InnoDB COMMENT='Customer support tickets linked to customers and optionally orders';

CREATE TABLE IF NOT EXISTS warehouse_inventory (
    inventory_id INT AUTO_INCREMENT PRIMARY KEY,
    product_id INT NOT NULL,
    warehouse_region ENUM('North', 'South', 'East', 'West') NOT NULL,
    stock_on_hand INT NOT NULL,
    reorder_point INT NOT NULL,
    last_restocked_date DATE NOT NULL,
    CONSTRAINT fk_inventory_product FOREIGN KEY (product_id) REFERENCES products(product_id),
    UNIQUE KEY uq_inventory_prod_region (product_id, warehouse_region)
) ENGINE=InnoDB COMMENT='Current regional warehouse stock levels per SKU';
