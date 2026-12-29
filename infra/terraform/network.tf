# Rede — VPC, 3 AZs, subnets públicas/privadas, IGW e NAT (#454)
#
# Topologia (ADR 0005):
# - 3 subnets públicas (nós K3s/ALB) em us-east-2a/b/c;
# - 3 subnets privadas dedicadas (RDS) em us-east-2a/b/c;
# - 1 NAT Gateway em us-east-2a para egress das subnets privadas (custo).
#
# O NAT único é SPOF de egress das private subnets; o data path/failover do
# RDS não depende do NAT. A opção por 3 NATs fica condicionada ao orçamento.

###############################################################################
# Network — VPC existente (10.0.0.0/16) mantida para não quebrar state
###############################################################################

resource "aws_vpc" "k3s" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = "k3s-vpc"
  }
}

# Subnets públicas (nós K3s / ALB). A subnet A mantém o nome histórico.
resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.k3s.id
  cidr_block              = "10.0.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true

  tags = {
    Name = "k3s-public-subnet-a"
    Tier = "public"
  }
}

resource "aws_subnet" "public_b" {
  vpc_id                  = aws_vpc.k3s.id
  cidr_block              = "10.0.2.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = true

  tags = {
    Name = "k3s-public-subnet-b"
    Tier = "public"
  }
}

resource "aws_subnet" "public_c" {
  vpc_id                  = aws_vpc.k3s.id
  cidr_block              = "10.0.3.0/24"
  availability_zone       = data.aws_availability_zones.available.names[2]
  map_public_ip_on_launch = true

  tags = {
    Name = "k3s-public-subnet-c"
    Tier = "public"
  }
}

# Subnets privadas (RDS Multi-AZ / DB subnet group). Sem rota para o IGW.
resource "aws_subnet" "private" {
  count = 3

  vpc_id            = aws_vpc.k3s.id
  cidr_block        = cidrsubnet("10.0.0.0/16", 8, 11 + count.index)
  availability_zone = data.aws_availability_zones.available.names[count.index]

  tags = {
    Name = "k3s-private-subnet-${count.index}"
    Tier = "private"
  }
}

resource "aws_internet_gateway" "k3s" {
  vpc_id = aws_vpc.k3s.id

  tags = {
    Name = "k3s-igw"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.k3s.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.k3s.id
  }

  tags = {
    Name = "k3s-public-rt"
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table_association" "public_b" {
  subnet_id      = aws_subnet.public_b.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table_association" "public_c" {
  subnet_id      = aws_subnet.public_c.id
  route_table_id = aws_route_table.public.id
}

###############################################################################
# NAT Gateway (1, em us-east-2a) e route table privada
###############################################################################

resource "aws_eip" "nat" {
  domain = "vpc"

  depends_on = [aws_internet_gateway.k3s]

  tags = {
    Name = "k3s-nat-eip"
  }
}

resource "aws_nat_gateway" "nat" {
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public.id

  depends_on = [aws_internet_gateway.k3s]

  tags = {
    Name = "k3s-nat-a"
  }
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.k3s.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.nat.id
  }

  tags = {
    Name = "k3s-private-rt"
  }
}

resource "aws_route_table_association" "private" {
  count = length(aws_subnet.private)

  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}
